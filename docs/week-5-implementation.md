# Week 5 — AI assistant (Part B: GenAI layer)

> Branch **`week-5`**: Part A (`week-3`) + the Week 4 `search` service + the new
> `ai-assistant` service described here.

Week 5 adds a GenAI layer: an **AI recruiter assistant** and a **candidate
guidance assistant**, built with **LangGraph**, **Claude** (Anthropic API,
`claude-opus-5-5`) and the **Qdrant** vector index from Week 4.

## 1. What was built (brief → implementation)

| Requirement | Implementation |
| --- | --- |
| Recruiter: top candidate recommendations | `POST /assistant/recruiter/shortlist` — semantic search over Qdrant + deterministic re-rank + LLM explanation |
| Recruiter: automatic resume summaries | `POST /assistant/recruiter/resume-summary` |
| Recruiter: job description optimization | `POST /assistant/recruiter/job-description` — suggestions + rewritten JD |
| Recruiter: ranking explanations | `POST /assistant/recruiter/ranking-explanation` |
| Candidate: "Am I a good fit?" | `POST /assistant/candidate/fit` |
| Candidate: "How should I improve my application?" | `POST /assistant/candidate/improve` |
| Candidate: "What does this requirement mean?" | `POST /assistant/candidate/explain-requirement` |
| Streaming / long-running reasoning | `?stream=true` → Server-Sent Events (relayed unbuffered by the gateway) |
| AI tasks must not block recruiters | `?mode=async` → 202 + task; durable `assistant_tasks` + in-process worker. Shortlist and JD optimization **default to async** |
| Semantic search & ranking with embeddings | Read-only queries of the `search` service's Qdrant `candidates` collection (same fastembed model) |
| Analytics: AI Assistant Usage | `assistant.query` events → analytics `ai_assistant_usage {recruiter_queries, candidate_queries, summaries_generated, by_kind}` |
| Observability | OTel spans per graph node + LLM call (`gen_ai.*`), Prometheus metrics, Grafana row |
| Tech stack | LangGraph 1.x, Anthropic Python SDK, Qdrant |

## 2. Architecture

```mermaid
flowchart LR
  gw["gateway :8080<br/>route 'assistant' (own breaker, 300s, SSE)"] --> api
  subgraph ai["ai-assistant :8009"]
    api["FastAPI router"] --> svc["AssistantService"]
    svc --> graphs["LangGraph graphs<br/>retrieve → build_context → generate"]
    svc --> tasks[("assistant_tasks")]
    worker["task worker (asyncio)"] --> tasks
    worker --> graphs
    graphs --> rm[("read-models<br/>job_docs / candidate_docs / score_docs")]
    graphs --> llm["LLMProvider<br/>Anthropic | Offline"]
    svc --> outbox[("outbox_events")]
    consumer["Kafka consumer"] --> rm
  end
  graphs -. "read-only vector search" .-> qdrant[("Qdrant 'candidates'<br/>(owned by search)")]
  llm -. "HTTPS (streaming)" .-> claude["Claude API<br/>claude-opus-5-5"]
  kafka["Kafka"] -->|"job.* candidate.* application.scored"| consumer
  outbox -->|"assistant.query (assistant-events)"| kafka --> analytics["analytics<br/>ai_assistant_usage"]
```

### Service layout (`services/ai-assistant`)

Same conventions as `scoring`/`search`: `config.py` (extends
`BaseServiceSettings`), `database.py`, `models.py`, Alembic migrations,
`router.py`, `dependencies.py` (`build_security` JWT verify), `setup_telemetry`,
outbox relay, `run_consumer`, Dockerfile, uv workspace member.

| Module | Role |
| --- | --- |
| `consumers.py` | Read-models from `job.upserted/deleted`, `candidate.upserted/deleted`, `application.scored` (idempotent upserts). Optional fields (`description`, `recruiter_id`, `resume_text`) are only overwritten when present. |
| `retrieval.py` | `QdrantCandidateRetriever` (fastembed + Qdrant, read-only, degrades to `{}` on failure). |
| `ranking.py` | Deterministic match: `0.45·skills_match + 0.35·semantic + 0.20·eligible`. |
| `graphs/` | One LangGraph `StateGraph` per capability; dependencies injected as runtime context (`context_schema=GraphDeps`). |
| `llm.py` | `LLMProvider` protocol, `AnthropicProvider`, `OfflineProvider`. |
| `service.py` | Validation, authz pre-checks, sync / SSE / task execution, interaction + outbox recording, metrics. |
| `worker.py` | Durable task queue worker (claim with `FOR UPDATE SKIP LOCKED`, lease-based recovery). |

### Each capability is a LangGraph graph

```
START → retrieve → build_context → generate → END
```

* **retrieve** loads read-models (and for shortlist / ranking explanation the
  Qdrant similarities) and computes the deterministic match/ranking. *The LLM
  explains scores; it never computes them* — rankings are reproducible and
  auditable.
* **build_context** builds the system prompt, the user prompt (data in
  `<job>`, `<candidate>`, `<candidates>`, `<score>`, `<question>` tags, marked as
  untrusted data to resist prompt injection from resumes/JDs) and a
  deterministic `offline_answer`.
* **generate** calls the provider; text deltas are emitted through LangGraph's
  custom stream writer, so `graph.astream(stream_mode=["custom","values"])`
  drives SSE while `graph.ainvoke` serves sync/async.

### Retrieval choice: Qdrant directly (read-only) vs. the search HTTP API

The assistant queries the search service's Qdrant `candidates` collection
**directly and read-only**, embedding the job text with the **same** local
model (`BAAI/bge-small-en-v1.5`). Why not call `GET /search/candidates`?

* That API is user-facing and JWT-gated (recruiter role). Async tasks run after
  the recruiter's request — and possibly after the 15-minute access token
  expired or a restart — so the worker would need to store user tokens or a
  service credential the platform doesn't have.
* It avoids an extra network hop and HTTP payload shaping per shortlist.
* Qdrant is the shared vector DB named in the brief; the **search service
  remains the only writer** of the index. The contract is small and documented:
  collection `candidates`, the embedding model, payload `{id, headline, skills}`.

Trade-off: the two services must keep the embedding model in sync
(`EMBEDDING_MODEL`). If Qdrant is unavailable the shortlist falls back to a
skills-match ranking over the read-model (`data.semantic_retrieval = false`).
The candidate pool is *semantic hits ∪ applicants of the job*.

### LLM provider (Claude)

`AnthropicProvider` (Anthropic Python SDK, `AsyncAnthropic`):

* model **`claude-opus-5-5`**, **adaptive thinking** (`thinking={"type":"adaptive"}`),
  explicit **`output_config.effort`**: `low` for candidate chat-style guidance,
  `medium` for summaries, rankings, shortlist and JD optimization;
* **always streams** (`client.beta.messages.stream(...)`, then
  `get_final_message()`), so long outputs never hit HTTP timeouts;
* **server-side refusal fallbacks**: `betas=["server-side-fallback-2026-07-01"]`,
  `fallbacks="default"` (set `LLM_SERVER_FALLBACKS=false` on Bedrock/Vertex/Foundry,
  which don't support it). Only text after the last `fallback` block is kept;
* checks **`stop_reason == "refusal"`** → `422` (category in the message);
  `max_tokens` is logged;
* **typed SDK errors** → domain errors: auth/permission/rate-limit/5xx/connection
  → `503`, bad request → `502`.

`OfflineProvider` (`LLM_PROVIDER=offline`) makes no network calls and returns
the rule-based `offline_answer` (streamed word by word). It is the default in
tests, and a usable degraded mode for deployments without a key.

## 3. API (via the gateway: `http://localhost:8080/api/v1/assistant`)

| Method & path | Role | Body |
| --- | --- | --- |
| `POST /recruiter/shortlist` | recruiter | `{job_id, top_k (1-20, default 5)}` — default **async** |
| `POST /recruiter/resume-summary` | recruiter | `{candidate_id}` |
| `POST /recruiter/job-description` | recruiter | `{job_id}` — default **async** |
| `POST /recruiter/ranking-explanation` | recruiter | `{job_id, candidate_id}` |
| `POST /candidate/fit` | candidate | `{job_id}` |
| `POST /candidate/improve` | candidate | `{job_id}` |
| `POST /candidate/explain-requirement` | candidate | `{job_id, requirement}` |
| `POST /tasks` | any | `{kind, input}` — queue any capability (role checked per kind) |
| `GET /tasks`, `GET /tasks/{id}` | owner | task status/result (others' tasks are 404) |

Query parameters on every capability endpoint:

* default / `?mode=sync` → `200 {interaction_id, kind, answer, data, model, stop_reason, usage, latency_ms}`
* `?stream=true` → `text/event-stream`: `start`, many `delta {text}`, then
  `final` (same JSON as sync) or `error {status_code, detail}`
* `?mode=async` → `202 {id, status: "pending", ...}`; poll `GET /tasks/{id}`
  until `succeeded` (`result` = the sync JSON) or `failed` (`error`).

**Authorization.** Role checks per endpoint; recruiters may use job-scoped
capabilities only on jobs they own (when the job carries `recruiter_id`);
candidates are always advised about **their own** profile (`candidate_id` is
the caller's user id — any `candidate_id` in the body is ignored) and only on
visible jobs (`published/processing/ready`, otherwise 404). 404/403/422 are
returned as plain HTTP errors before any streaming or queuing starts.

```bash
TOKEN=...   # recruiter access token from /api/v1/auth/login
curl -N -X POST "http://localhost:8080/api/v1/assistant/recruiter/resume-summary?stream=true" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"candidate_id": "<uuid>"}'

curl -X POST "http://localhost:8080/api/v1/assistant/recruiter/shortlist" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"job_id": "<uuid>", "top_k": 5}'          # → 202 {id: ...}
curl "http://localhost:8080/api/v1/assistant/tasks/<id>" -H "Authorization: Bearer $TOKEN"
```

## 4. Non-blocking execution

* Tasks are rows in `assistant_tasks` (`id, kind, status pending|running|succeeded|failed,
  input, result, error, owner_id, owner_role, attempts, timestamps`).
* The worker (`WORKER_CONCURRENCY` asyncio slots, default 2) is woken immediately
  on submit and also polls. Claiming uses `SELECT … FOR UPDATE SKIP LOCKED`, so
  several replicas can share the queue.
* **Restart safety**: pending tasks are picked up on start; a `running` task
  whose lease (`TASK_LEASE_SECONDS`, 900s) expired is re-queued, and failed for
  good after 3 attempts.
* Task completion, the `AssistantInteraction` and the outbox event commit in
  **one transaction**.
* The gateway's `assistant` upstream has its own circuit breaker, a 300 s
  timeout and streams the upstream body (SSE isn't buffered).

## 5. Usage analytics

Every finished run (sync, stream or async; succeeded or failed) writes an
`AssistantInteraction` and stages an **`assistant.query`** event on the new
topic **`assistant-events`** in the same commit:

```json
{"id", "kind", "role", "user_id", "job_id", "candidate_id",
 "input_tokens", "output_tokens", "latency_ms", "status"}
```

`analytics` consumes it idempotently (`ProcessedEvent`) into `assistant_facts`
and `GET /api/v1/analytics/metrics` returns:

```json
"ai_assistant_usage": {"recruiter_queries": 3, "candidate_queries": 2,
                       "summaries_generated": 1, "by_kind": {"shortlist": 1, ...}}
```

`summaries_generated` counts successful `resume_summary` runs; query counts
include failures.

## 6. Observability

* **Traces**: `assistant.run` (kind, role, mode, task id) → `assistant.node.retrieve`
  / `build_context` / `generate` → `llm.generate` with `gen_ai.system`,
  `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`,
  `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons`, effort,
  fallback/refusal flags; `retrieval.qdrant_search` (hits, degraded). Plus the
  usual FastAPI/SQLAlchemy/httpx spans and consumer/outbox spans.
* **Metrics** (`/metrics`, scraped as `ai-assistant:8009`):
  `smarthire_assistant_requests_total{kind,role,status}`,
  `smarthire_llm_tokens_total{direction}`,
  `smarthire_assistant_latency_seconds{kind}`,
  `smarthire_assistant_tasks_total{kind,transition}`.
* **Grafana**: "AI assistant (Part B)" row in *SmartHire overview*.

## 7. Running it

```bash
./scripts/generate-keys.sh
export ANTHROPIC_API_KEY=sk-ant-...     # your key; never commit it
docker compose up --build
# apply migrations once (as for every service), e.g.:
docker compose exec ai-assistant uv run --no-sync alembic upgrade head
docker compose exec analytics   uv run --no-sync alembic upgrade head
```

* Compose passes `ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY:-}` through from your
  shell or a root `.env` file (git-ignored). Without a key, use
  `LLM_PROVIDER=offline docker compose up` for deterministic rule-based answers.
* Locally (outside Docker) the SDK also picks up `ANTHROPIC_AUTH_TOKEN` or an
  `ant auth login` profile — no key in code or config files.
* Other settings (`services/ai-assistant/.env.example`): `LLM_MODEL`
  (`claude-opus-5-5`), `LLM_SERVER_FALLBACKS`, `QDRANT_URL`, `EMBEDDING_MODEL`
  (must match `search`), `WORKER_CONCURRENCY`, `TASK_LEASE_SECONDS`.
* The first shortlist downloads the fastembed ONNX model (~130 MB) into the
  container, like the `search` service.

## 8. Tests

All offline (no Anthropic, Qdrant server or Kafka): `OfflineProvider`, a fake
retriever / in-memory Qdrant, file-backed SQLite, ephemeral RSA keys.

```bash
cd services/ai-assistant && uv run pytest     # graphs, API/authz, SSE, tasks, consumers, LLM, retrieval
cd services/analytics   && uv run pytest     # + ai_assistant_usage
cd services/gateway     && uv run pytest     # + assistant route (SSE relay, 503)
uv run ruff check libs services
```

The Anthropic provider is tested against a fake SDK client (request shape:
model, adaptive thinking, effort, fallbacks; streaming deltas; fallback-block
handling; refusal; typed error mapping).

## 9. Files touched outside the new service

Kept small and additive so they merge with concurrent Part A work:

* `libs/smarthire_common/smarthire_common/events/__init__.py` — `TOPIC_ASSISTANT`, `ASSISTANT_QUERY`.
* `services/jobs/app/events.py` — `job.upserted` + `description`, `recruiter_id`.
* `services/candidates/app/service.py` — `candidate.upserted` + `resume_text` (first 20,000 chars).
* `services/analytics/*` — `AssistantFact`, consumer branch, `ai_assistant_usage`, migration `c3d4e5f6a7b8`.
* `services/gateway/app/{config,main,proxy}.py` — `assistant` upstream with streaming + timeout.
* `docker-compose.yml`, `observability/prometheus/prometheus.yml`, Grafana dashboard JSON, `README.md`.

## 10. Known limitations

* No real Claude API call was made while building this (no key in the dev
  environment); the Anthropic path is verified against a fake SDK client.
* The worker runs in the API process; at higher volume it can be split into its
  own deployment (same code, `WORKER_ENABLED` on the worker only).
* Recruiter-owned-job checks only apply once `job.upserted` carries
  `recruiter_id` (older jobs without it are open to every recruiter, as in Part A).
