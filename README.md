# SmartHire — Intelligent Workforce Orchestration & Recruitment Platform

Backend for **SmartHire**, TalentSphere Inc.'s recruitment automation platform —
built as **fault-isolated microservices** in a monorepo (uv workspace).

> **Status:** Week 1–2 delivered and split into independent services.
> Job & candidate management, JWT auth (RBAC), the candidate application
> workflow, and a **Temporal**-orchestrated job publishing pipeline — each
> running as its own deployable service with its own database, communicating over
> **Kafka**. If one service goes down, the others keep working.

![SmartHire architecture](docs/architecture.svg)

Deep dives: [docs/architecture.md](docs/architecture.md) ·
[docs/microservices.md](docs/microservices.md) ·
[docs/week-1-2-flows.md](docs/week-1-2-flows.md)

## Services

| Service | Port | Database | Role |
| --- | --- | --- | --- |
| **gateway** | 8080 | — | Single entry point: routing, JWT-aware proxy, per-upstream circuit breakers, Redis rate limiting |
| **auth** | 8001 | auth | Users; issues RS256 JWTs (access + refresh) |
| **candidates** | 8002 | candidates | Candidate + profile management; emits `candidate.*` events |
| **jobs** (+ Temporal worker) | 8003 | jobs | Job management + publishing workflow (`processing → ready`); emits `job.*` events |
| **applications** | 8004 | applications | Apply workflow (duplicate/eligibility/limit/idempotency, stage tracking); keeps local read-models from `job.*`/`candidate.*`; emits `application.*` |
| **scoring** | 8005 | scoring | On `application.created`, computes a skills-match score from local read-models; emits `application.scored` |
| **notifications** | 8006 | notifications | Consumes `application.*`; records a notification per candidate ("Application received", stage updates) |
| **analytics** | 8007 | analytics | Consumes all events into idempotent fact tables; `GET /analytics/metrics` (recruiter-only) |

Shared code (config, async DB, RS256 security, Kafka events, observability,
errors) lives in `libs/smarthire_common`.

**Observability:** every service exports OpenTelemetry traces → **Jaeger**
(:16686), exposes Prometheus `/metrics` → **Prometheus** (:9090) + **Grafana**
(:3000), and logs structured JSON with trace correlation.

## Architecture at a glance

```mermaid
flowchart LR
  client["Client"] -->|/api/v1/*| gw["API Gateway :8080<br/>breakers · rate limit"]
  gw --> auth["auth :8001"] --- authdb[("auth-db")]
  gw --> cand["candidates :8002"] --- canddb[("candidates-db")]
  gw --> jobs["jobs :8003"] --- jobsdb[("jobs-db")]
  gw --> app["applications :8004"] --- appdb[("applications-db<br/>+ read-models")]
  gw --> scoring["scoring :8005"] --- scoredb[("scoring-db")]
  gw --> notif["notifications :8006"] --- notifdb[("notifications-db")]
  gw --> analytics["analytics :8007"] --- statsdb[("analytics-db")]

  auth -->|user.*| kafka{{"Kafka"}}
  cand -->|candidate.*| kafka
  jobs -->|job.*| kafka
  app -->|application.*| kafka
  kafka -->|job.* candidate.*| app
  kafka -->|candidate.* job.* application.*| scoring
  scoring -->|application.scored| kafka
  kafka -->|application.*| notif
  kafka -->|all topics| analytics

  jobs -->|publish workflow| temporal["Temporal"] --> worker["jobs-worker"] --- jobsdb

  svc["every service"] -. OTLP .-> otel["OTel Collector"] --> jaeger["Jaeger"]
  prom["Prometheus"] -. scrapes /metrics .-> svc
  prom --> grafana["Grafana"]
```

> Observability (Week 3): every service exports OpenTelemetry traces → Jaeger
> (:16686) and exposes `/metrics` → Prometheus (:9090) + Grafana (:3000).
> `search` (Qdrant-backed semantic search) is Week 4; the `ai-assistant` (LangGraph +
> Claude, :8009) is Week 5 — both on the `week-5` branch
> ([docs/week-5-implementation.md](docs/week-5-implementation.md)).

Full component + sequence diagrams: [docs/architecture.md](docs/architecture.md#21-detailed-component-diagram).

## How fault isolation works

- **Database per service** — no shared DB failure domain.
- **Stateless RS256 JWT** — auth signs; every service verifies with the public
  key, so auth downtime doesn't block authenticated requests.
- **Event-driven read-models** — the applications service checks apply-time
  eligibility against its *own* copies of job/candidate state (fed by Kafka), so
  it keeps accepting applications even when Jobs or Candidates is down.
- **Gateway circuit breakers** — a failing upstream trips only its own breaker
  (fast 503 on those routes); the gateway and other routes stay healthy.
- **Transactional outbox** — each service stages domain events in its own `outbox_events` table before committing state, then a background relay publishes them to Kafka and marks them sent. This preserves event delivery across transient Kafka outages without making the request path slower or brittle.

## Tech stack

Python 3.12 · FastAPI · SQLAlchemy 2 (async) · PostgreSQL · Alembic · Pydantic v2
· **Temporal** (job publishing) · **Kafka** + **Schema Registry** (domain events,
JSON Schema contracts) · **Celery + RabbitMQ** (email delivery) · **MongoDB**
(analytics event store) · Redis (rate limit) · PyJWT (RS256) + Argon2 (pwdlib)
· OpenTelemetry, Prometheus, Grafana, Jaeger · Docker Compose · uv · ruff · pytest
· GitHub Actions CI.

Product requirements, use cases and traceability: [docs/PRD.md](docs/PRD.md).

## Run locally

Prerequisites: [uv](https://docs.astral.sh/uv/), Docker. 

```bash
# 1. Generate the dev RS256 keypair (writes keys/, gitignored)
./scripts/generate-keys.sh

# 2. Bring up everything: per-service DBs + Redis + Kafka + Temporal + services
docker compose up --build
#    Gateway → http://localhost:8080    Temporal UI → http://localhost:8088
#    Each service migrates its own database on start; no manual step.
#    Set ANTHROPIC_API_KEY for the AI assistant (or LLM_PROVIDER=offline without a key).
#    The first start downloads the embedding model once (cached in a volume).
```

Run services from source instead (faster iteration): start infra with
`docker compose up -d auth-db candidates-db jobs-db applications-db redis kafka temporal`,
apply each service's migrations (`cd services/<svc> && uv run alembic upgrade head`;
containers do this themselves), then run each with `uv run uvicorn app.main:app --port <port>` (and the jobs
worker with `uv run python -m app.worker`). See
[docs/microservices.md](docs/microservices.md) for the exact commands.

## Tests

```bash
uv sync --all-packages
uv run ruff check libs services scripts
./scripts/test-all.sh                       # every package's tests (CI runs the same)
uv run python scripts/load_test.py --help   # load test against a running stack
```

### Running the whole system like QA (needs the stack up)

```bash
# Gateway rate limit is 120 req/min per client; raise it for the data runs:
RATE_LIMIT_PER_MINUTE=100000 docker compose up -d --build

uv run python scripts/seed.py        # 3 recruiters, 6 jobs, 12 candidates, applications
uv run python scripts/e2e.py         # 54 end-to-end checks through the gateway
./scripts/db_check.sh                # row counts / samples straight from every DB + Mongo
uv run python scripts/negative.py    # abuse + auth tests, then failure injection
                                     # (stops/restarts Kafka, RabbitMQ, Qdrant, Mongo,
                                     #  Redis, a DB, the Temporal worker; poison event)
```

Findings from running these are in [docs/qa-report.md](docs/qa-report.md).

## Limitations & next steps

Background tasks retry and then dead-letter failed events (nothing is dropped),
state and events commit in one transaction, and traces follow an event through
Kafka and Temporal — see
[docs/week-3-implementation.md §6](docs/week-3-implementation.md#6-reliability-workflow-and-domain-gaps-closed).

**Ownership checks** run alongside role checks: a candidate record is keyed by the
owner's user id, jobs can only be changed by their recruiter, and recruiters only
see applications and scores for their own jobs. Dead-lettered events can be
replayed with `python -m smarthire_common.events.replay`. See
[docs/week-3-implementation.md §7](docs/week-3-implementation.md#7-remaining-gaps-closed-ownership-scale-tech-stack).
Part B (semantic search, AI assistant) is Weeks 4–5.

## Roadmap

| Week | Focus | Status |
| --- | --- | --- |
| 1 | Foundation + job/candidate management | ✅ |
| 2 | Application workflow + Temporal publishing | ✅ |
| — | Microservices decomposition (fault isolation) | ✅ |
| 3 | Background workers (scoring/notifications/analytics) + observability | ✅ |
| 4 | Embeddings + semantic search (GenAI) | ✅ (`search` service, `week-4`/`week-5` branches) |
| 5 | AI assistant + recommendations (LangGraph + Claude) | ✅ (`ai-assistant` service, `week-5` branch — [docs](docs/week-5-implementation.md)) |

Deep dive: [docs/week-3-implementation.md](docs/week-3-implementation.md).
