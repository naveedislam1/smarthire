# SmartHire — QA report

What was tested, what broke, what was fixed, and what is still open. Everything
here was run against the full Docker Compose stack (all 10 services plus Kafka,
Schema Registry, PostgreSQL ×8, MongoDB, Redis, RabbitMQ, Qdrant, Temporal,
Mailpit and the observability stack), through the gateway, like an end user.

## 1. Results

| Suite | Result | How to run |
|-------|--------|------------|
| Unit and API tests (11 packages) | **172 passed** | `./scripts/test-all.sh` |
| Lint | clean | `uv run ruff check .` |
| End-to-end user flow | **54 / 54 checks** | `uv run python scripts/e2e.py` |
| Input and authorization abuse | **89 / 89 passed** | `uv run python scripts/negative.py --only input` |
| Failure injection (Kafka, RabbitMQ, Qdrant, MongoDB, Redis, a service, a database, the Temporal worker, a poison event) | **27 / 27 passed** | `uv run python scripts/negative.py --only resilience` |
| Rate limiting (limit 30/min) | 429 after the 30th request; spoofed `X-Forwarded-For` does not bypass | manual burst |
| Database audit | outbox backlog 0, consumer lag 0 in all 6 groups, 106/106 emails sent | `./scripts/db_check.sh` |
| Migrations | one Alembic head per service, applied automatically on start | — |

**Not covered:** the live Claude model (tests ran with `LLM_PROVIDER=offline`),
and the throughput test `scripts/load_test.py` (written, not run here).

### Test data

`scripts/seed.py` creates, through the public APIs only (no database shortcuts):
3 recruiters, 6 published jobs (different skills, locations, employment types,
mandatory skills, minimum experience), 12 candidates with profiles and uploaded
resumes, and about 36 application attempts. Under-qualified candidates are
correctly refused (422); the rest move through screening, interview (with notes
and a scheduled interview) and rejection. Across all runs the database ended with
about 108 users, 67 candidates, 35 jobs, 61 applications, 580 events and 106
notifications.

### What the end-to-end flow covers

Register and log in (both roles) → candidate profile and resume upload (skills
merged) → recruiter creates a draft (hidden from candidates, other recruiter gets
403) → publish through Temporal → job search → apply (duplicate refused) →
stage changes (illegal jump refused), notes, interview → score computed
asynchronously → in-app notification and email delivered by Celery over RabbitMQ
(seen in Mailpit) → analytics metrics and MongoDB timeline → semantic search for
jobs and candidates → every AI assistant capability, an async task and an SSE
stream → AI usage metrics → event contracts present in the Schema Registry.

### What the abuse and failure suites cover

* **Authentication:** no token, garbage token, tampered signature, `alg=none`
  forged token, wrong password, unknown user, duplicate email, invalid payloads.
* **Authorization:** role checks and ownership checks (another recruiter's job,
  application, scores and AI results; another candidate's profile, resume and
  notifications; applying as someone else).
* **Business rules:** apply to a draft or missing job, missing mandatory skill,
  too little experience, duplicates, illegal stage jumps, withdrawing twice,
  moving a withdrawn application, invalid or out-of-range values.
* **Hostile input:** SQL injection strings, script tags, 5000-character and NUL
  inputs, malformed ids, pagination abuse, empty/executable/fake-PDF/oversize
  uploads.
* **Failure injection:** each dependency stopped while the system is in use, then
  restarted: writes keep working or fail fast with 5xx, unrelated features stay up,
  nothing is lost, and everything catches up afterwards.
* **Poison message:** a malformed event is dead-lettered, counted in
  analytics, and does not stop any consumer.

## 2. Defects found by this testing — all fixed

| # | Defect | Impact | Fix |
|---|--------|--------|-----|
| 1 | A clean `docker compose up` returned 500 on every call: migrations were a manual step | Demo would fail on a fresh machine | Each service runs `alembic upgrade head` before it starts |
| 2 | A NUL character in any text field (register, job create, job search) caused an HTTP 500 | Anyone could trigger server errors | Shared middleware returns 422 (tests added; my first version had a recursion bug that broke SSE streaming, caught by the existing streaming test and fixed with a regression test) |
| 3 | After a RabbitMQ outage, the email was never sent (row stuck `pending`), and the Kafka event was dead-lettered | Silent loss of confirmation emails | Queueing is fail-soft; a sweeper re-queues stale pending emails every 30 s (tests added); verified live |
| 4 | Qdrant outage returned HTTP 500 on search | Misleading, not retryable | Returns 503 "temporarily unavailable" (test added) |
| 5 | The embedding model was downloaded during the first user request, exceeding the gateway's 5 s timeout (503/timeouts) and lost on every container recreate | Flaky first use, needs internet at runtime | Loaded at startup, cached in a volume |
| 6 | The JWT **private** key was mounted into all 9 services although only `auth` signs tokens | One compromised service could forge any user's token (contradicted the PRD) | Other services mount only `jwt_public.pem` (verified inside the containers) |
| 7 | No size limits: a job with 5000 skills or a huge description was accepted | Storage and event fan-out abuse | Limits on input models (50 skills × 64 chars, 50 000-char description, 100 profile skills) |
| 8 | (Regression I introduced in 7, caught by the failure suite) the limits also applied to response models, so one oversized stored job made `GET /jobs` return 500 for everyone | Would have been an outage | Limits moved to input models only; regression tests added |

## 3. Open findings — for discussion

Ordered by how much I would worry in production.

| Sev | Finding | Why it matters | Suggested fix |
|-----|---------|----------------|---------------|
| High | **Anyone can self-register as a recruiter** (`role` is chosen by the caller) | A stranger gets recruiter powers: creates jobs, reads candidate data via search and the AI assistant | Admin approval or invite for the recruiter role |
| High (prod) | **Infrastructure defaults**: `guest/guest` on RabbitMQ, `smarthire/smarthire` on every Postgres, no authentication on MongoDB, Redis and Qdrant; every port is published on the host and services are reachable directly, bypassing the gateway's rate limit | Fine for a laptop, not for a shared environment | Secrets from env/secret store, internal network only, only the gateway published |
| Medium | **No token revocation, logout or refresh rotation**; no account lockout (login is throttled only by the shared per-IP rate limit) | A stolen refresh token stays valid for days | Rotating refresh tokens with a deny-list; per-account login throttling |
| Medium | **No rebuild path for read-models.** If Kafka loses data, the other services never learn about older users, jobs and candidates (this showed up as stale rows from an earlier run: 2 users, 1 job, 1 candidate not known downstream). The replay tool only handles dead letters | Permanent drift after a Kafka incident | A "re-emit all current rows" command per service |
| Medium | **Prompt injection is untested against the real model** (tests use the offline provider). Tools are scoped to the caller's own data server-side, which limits the damage | Needs one pass with a live key | Run the injection strings from `negative.py` with `LLM_PROVIDER=anthropic` |
| Low | A brand-new candidate cannot apply while Kafka is down: 422 "Unknown candidate" (the read-model hasn't heard of them yet) | Misleading error during an outage | Return 409/503 "still syncing, retry", or ask the candidates service directly |
| Low | Rate limiter fails open if Redis is down; the key is the peer IP, so behind a load balancer or NAT everyone shares one bucket | Throttling disappears during a Redis outage; unfair limits behind proxies | Trust `X-Forwarded-For` only from the known proxy; per-instance fallback limit |
| Low | Duplicate email possible in a rare race (two Celery tasks for the same row run at once) | Cosmetic | Row lock or atomic status update before sending |

Observations I did not test and so am **not** claiming as defects: the search
service calls the Qdrant and embedding clients synchronously inside async
handlers (could block the event loop under load); worth a look with
`scripts/load_test.py`.

## 4. What this shows

* The core promises held under failure: state changes and events commit
  together (outbox), a dead dependency degrades only its own feature, and after
  recovery every queued event is delivered exactly once in effect (idempotent
  consumers) — Kafka, scoring, notifications, RabbitMQ, Qdrant, MongoDB, a
  database and the Temporal worker were each taken down while in use.
* The testing found 8 real defects (one introduced and caught within this session);
  all are fixed and covered by tests or by the scripts above, which can be rerun
  at any time.
