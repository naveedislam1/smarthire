# SmartHire — Architecture

SmartHire is a **fault-isolated microservices** backend for recruitment
automation, built as a **monorepo** (uv workspace). It implements the Week 1–2
scope (job & candidate management, JWT auth + RBAC, the candidate application
workflow, and a Temporal-orchestrated job publishing pipeline) as five
independently deployable services.

Companion docs: [microservices.md](microservices.md) (run guide + fault-isolation
walkthrough) · [IMPLEMENTATION.md](IMPLEMENTATION.md) (per-file reference).

## 1. Design goals

- **Fault isolation** — if one service is down, the others keep working.
- **Scalability** — async everywhere; long-running work off the request path.
- **Consistency where it matters** — strong within a service (its own DB), and
  eventual across services (via events), which is the right trade for this domain.
- **Clean separation of concerns** — one bounded context per service.

## 2. System overview

```
   client ──▶ gateway :8080  (JWT-aware proxy · per-upstream circuit breakers · Redis rate limit)
                 │
   ┌──────┬──────┼───────┬───────────┬──────────┬───────────────┬──────────────┐
   ▼      ▼      ▼       ▼           ▼          ▼               ▼              ▼
 auth  candidates jobs  applications  scoring   notifications   analytics      (search*)
 :8001   :8002  :8003+T  :8004        :8005      :8006           :8007          :8008
   │      │      │        │            │          │               │              │
 auth-db cand-db jobs-db  apps-db     scoring-db  notif-db       analytics-db   Qdrant*
         │        │        ▲ ▲         ▲ ▲                        ▲
   candidate.* │  job.*    │ │ consumes│ │ consumes               │ consumes ALL topics
         └──────┴──────────┼─┴─────────┼─┴──────────────────────┐ │
   application.*  ─────────┘           │        ┌───────────────┘ │
   user.* (auth) ──────────▶  K A F K A ◀───────┴── application.scored (scoring)
                                   ▲
      Temporal ◀── jobs starts JobPublishingWorkflow; jobs-worker runs it ──▶ jobs-db

   Observability: every service ──OTLP──▶ OTel Collector ──▶ Jaeger :16686
                  Prometheus :9090 scrapes /metrics ──▶ Grafana :3000
   (* search + Qdrant are Week 4, on the `week-4` branch — not on main)
```

Every service = FastAPI app + its own PostgreSQL database (search uses Qdrant;
gateway is stateless) + Alembic + `/health` (liveness) and `/ready` (dependency
check). Shared cross-cutting code — config, async DB, RS256 security, Kafka
events + outbox, and observability — lives in `libs/smarthire_common`.

![SmartHire architecture](architecture.svg)

### 2.1 Detailed component diagram

```mermaid
flowchart LR
  client["Client / Postman"]

  subgraph EDGE["Edge"]
    gw["API Gateway :8080<br/>routing · circuit breakers · rate limit"]
    redis[("Redis<br/>rate-limit state")]
  end

  subgraph CORE["Core services (Week 1–2) — each owns its DB, /health + /ready"]
    auth["auth :8001<br/>signs RS256 JWT"]
    cand["candidates :8002"]
    jobs["jobs :8003"]
    worker["jobs-worker<br/>Temporal activities"]
    app["applications :8004<br/>apply + read-models"]
  end

  subgraph WORKERS["Event-consumer services (Week 3)"]
    scoring["scoring :8005<br/>skills-match score"]
    notif["notifications :8006<br/>candidate alerts"]
    analytics["analytics :8007<br/>metrics API"]
  end

  authdb[("auth-db")]
  canddb[("candidates-db")]
  jobsdb[("jobs-db")]
  appdb[("applications-db<br/>+ job_refs / candidate_refs")]
  scoredb[("scoring-db<br/>+ read-models")]
  notifdb[("notifications-db")]
  statsdb[("analytics-db<br/>fact tables")]

  subgraph BUS["Async backbone"]
    kafka{{"Kafka topics<br/>candidate · job · application · scoring · user"}}
    temporal["Temporal<br/>JobPublishingWorkflow"]
  end

  subgraph OBS["Observability (Week 3)"]
    otelc["OTel Collector"]
    jaeger["Jaeger :16686"]
    prom["Prometheus :9090"]
    graf["Grafana :3000"]
  end

  client -->|HTTPS /api/v1/*| gw
  gw <--> redis
  gw -->|proxy + per-upstream breaker| auth
  gw -->|proxy + per-upstream breaker| cand
  gw -->|proxy + per-upstream breaker| jobs
  gw -->|proxy + per-upstream breaker| app
  gw -->|proxy + per-upstream breaker| scoring
  gw -->|proxy + per-upstream breaker| notif
  gw -->|proxy + per-upstream breaker| analytics

  auth --- authdb
  cand --- canddb
  jobs --- jobsdb
  worker --- jobsdb
  app --- appdb
  scoring --- scoredb
  notif --- notifdb
  analytics --- statsdb

  auth -->|user.*| kafka
  cand -->|candidate.*| kafka
  jobs -->|job.*| kafka
  app -->|application.*| kafka
  worker -->|job.upserted on ready/failed| kafka
  jobs -->|start workflow| temporal
  temporal --> worker

  kafka -->|job.* + candidate.*| app
  kafka -->|candidate.* job.* application.*| scoring
  scoring -->|application.scored| kafka
  kafka -->|application.*| notif
  kafka -->|all topics| analytics

  auth -. OTLP .-> otelc
  gw -. OTLP .-> otelc
  scoring -. OTLP .-> otelc
  otelc --> jaeger
  prom -. scrape /metrics .-> gw
  prom --> graf
```

Notes: all services **verify** JWTs locally with auth's public key — there is no
runtime call to auth (stateless). Solid arrows to `Kafka`/`Temporal` are the
async backbone; solid `---` lines are a service to its **own** database; dotted
lines are telemetry (every service exports OTLP traces to the collector and
exposes `/metrics` for Prometheus — only a few are drawn to keep it readable). No
cross-service database links exist.

## 3. Services & data ownership

| Service | Port | Owns (DB) | Responsibilities | Publishes | Consumes |
| --- | --- | --- | --- | --- | --- |
| **gateway** | 8080 | — | routing, JWT-aware proxy, per-upstream circuit breakers, Redis rate limiting | — | — |
| **auth** | 8001 | `auth` (users) | register / login / refresh / me; **signs** RS256 JWTs | — | — |
| **candidates** | 8002 | `candidates` (candidates, profiles) | candidate + profile CRUD | `candidate.*` | — |
| **jobs** (+ worker) | 8003 | `jobs` (jobs) | job CRUD + Temporal publishing (`processing → ready`) | `job.*` | — |
| **applications** | 8004 | `applications` (applications + `job_refs`/`candidate_refs` read-models) | apply, stage transitions, withdraw | `application.*` | `job.*`, `candidate.*` |
| **scoring** | 8005 | `scoring` (+ read-models) | skills-match scoring on apply | `application.scored` | `candidate.*`, `job.*`, `application.*` |
| **notifications** | 8006 | `notifications` | per-candidate notifications (email-sim) | — | `application.*` |
| **analytics** | 8007 | `analytics` (fact tables) | Part A metrics (`/analytics/metrics`) | — | all topics |

**Database per service** is the backbone of fault isolation: no shared DB failure
domain, and no cross-service JOINs. IDs that point at other services
(`recruiter_id`, `job_id`, `candidate_id`) are plain UUIDs, **not** foreign keys.

### 3.1 Why each service exists (rationale)

The split follows one rule: **one bounded context per service, and anything that
reacts to an event becomes its own consumer service** — so new capability is added
without touching (or risking) the services already in production.

- **gateway** — a single, stable entry point for clients, and the one place to
  concentrate cross-cutting edge concerns (routing, auth header pass-through,
  rate limiting, and **per-upstream circuit breakers** so one slow/down service
  can't cascade). Kept stateless so it scales and redeploys freely.
- **auth** — identity and the **RS256 private key** live in exactly one blast
  radius. Because it only *signs* and everyone else *verifies* with the public
  key, auth can be down without blocking authenticated traffic.
- **candidates / jobs / applications** — the three core write-domains, separated so
  each owns its data and lifecycle. `applications` keeps **local read-models**
  (`job_refs`/`candidate_refs`) so apply-time checks survive Jobs/Candidates being
  down — the concrete payoff of the event-driven split.
- **jobs-worker** — long-running publishing work runs off the request path on
  **Temporal** (durable, retriable, idempotent), so a partial failure never leaves
  a half-published job and a hiring spike never blocks the API.
- **scoring** (Week 3) — candidate scoring is a *reaction* to `application.created`,
  not part of the apply request. Isolating it keeps apply fast, lets scoring scale
  independently, and makes the algorithm swappable (heuristic now, ML later)
  without redeploying `applications`.
- **notifications** (Week 3) — sending alerts is a side-effect that must not slow
  or fail the apply request. A separate terminal consumer means a notification
  outage never affects applying, and new channels (email/SMS/push) are added here
  alone.
- **analytics** (Week 3) — reporting has a very different read/write and scaling
  profile from the transactional services. A dedicated consumer builds its own
  **fact tables** from the event stream (idempotent, dedup by `event_id`), so
  metrics never add load or coupling to the operational databases.
- **search** (Week 4, `week-4` branch) — semantic retrieval needs a **vector DB
  (Qdrant)**, a fundamentally different store. Keeping it separate means embeddings
  and ANN search scale on their own and the embedding model is swappable.

The throughline: **each Week 3–5 capability is a new service that consumes
existing events** — scoring/notifications/analytics (and later search,
ai-assistant) were added *without modifying* the core services, which is exactly
the benefit the event-driven, database-per-service architecture was chosen to buy.

## 4. Request/data flow inside a service

```
HTTP → gateway → router → service → repository → (its own) PostgreSQL
                            │
                            ├─ raises SmartHireError → JSON error (handler)
                            ├─ writes business state + stages domain events in `outbox_events`
                            └─ background outbox relay publishes to Kafka and marks rows as sent
```

Each service keeps the same layering: **router** (HTTP + access control),
**service** (business rules), **repository** (SQL), **models** (ORM). Eventing is
now transactional: when a service updates its own DB, it also inserts the domain
`EventEnvelope` into a local `outbox_events` table in the same transaction. A
background relay later publishes the pending rows to Kafka and marks them
`published` once the broker acknowledges them.

## 5. Authentication & authorization (RS256)

- **Asymmetric JWT.** The **auth** service holds the private key and signs access
  (~15 min) + refresh (~7 day) tokens. Every other service verifies with the
  **public key** only (`smarthire_common.security.build_security`). Consequence:
  auth being down does not stop other services from validating requests.
- **Stateless.** Tokens carry `sub` (user id), `role`, `type`, `exp`, `jti`;
  verification needs no DB call on the hot path.
- **RBAC.** `require_role(...)` guards routes — recruiters manage jobs and view
  the candidate pool; candidates apply and manage their own data. The gateway
  proxies the `Authorization` header; each service enforces its own rules
  (defence in depth).
- **Passwords** are Argon2id (`pwdlib`), stored only by auth.
- **Ownership checks (alongside roles).** Role answers *what* you may do;
  ownership answers *whose* data you may touch. A candidate's record is **keyed by
  their user id** (`candidate.id == auth user_id`), so the applicant's
  `candidate_id` equals their token `sub`. The shared helper
  `security.ensure_owner(identity, owner_id, allow_roles=...)` enforces this:
  candidates may only read/modify their **own** candidate record, profile and
  applications (apply/get/list/withdraw), while recruiters keep read access to the
  candidate pool and drive stage transitions. Because the applicant id *is* the
  user id, the check needs no cross-service lookup.

## 6. Workflows

### Candidate application workflow (applications service)

`POST /applications` runs its rules in order: **eligibility** (candidate + job
exist locally and the job is `published`/`ready`) → **duplicate handling** (DB
`UNIQUE(job_id, candidate_id)`; an `Idempotency-Key` turns a retry into a safe
no-op, else 409) → **application limit** (cap on active applications). It then
walks a validated state machine (`applied → screening → interview → offer →
hired`, plus `rejected`/`withdrawn`), appending each transition to
`stage_history`. Eligibility is checked against **local read-models**, so applying
survives Jobs/Candidates downtime.

### Job publishing workflow (jobs service + Temporal)

```
POST /jobs/{id}/publish  → status: processing (committed), returns 202
      ▼ (Temporal)
   breakdown_job → extract_job_skills_keywords → mark_job_ready   → status: ready
        └──────── on failure (after retries) ──▶ mark_job_failed  → status: failed
```

Each activity is **idempotent** and **retried** by Temporal; a partial failure
ends as `failed`, never a half-written `ready`. Content breakdown + skill/keyword
extraction are **heuristic (no GenAI)** — GenAI is Part B (Weeks 4–5).

## 7. Event-driven integration (Kafka)

- Topics: `candidate-events`, `job-events`, `application-events`. Every message is
  an `EventEnvelope` (`event_id`, `type`, `occurred_at`, `data`).
- Producers do not publish directly inside the request path. Instead they call
  `stage_event(session, topic, envelope)` within the same DB transaction that
  writes the domain change. The database stores the event in `outbox_events` and
  the relay loop publishes it asynchronously to Kafka.
- The **applications** service consumes `job.upserted`/`job.deleted` and
  `candidate.upserted`/`candidate.deleted` into local `job_refs`/`candidate_refs`
  tables. Handlers are **idempotent** (upsert/delete by id), so redelivery is safe.
- The producer/consumer are **fail-soft**: a Kafka outage degrades eventing
  (read-models go stale) but never crashes a service. The outbox also protects
  the write path from losing domain events during a transient broker outage.
- Trade-off: **eventual consistency** — a just-published job may take a moment to
  become applyable. Acceptable for this domain.

## 8. The gateway & resilience

- One `Upstream` (with its own async circuit breaker) per service. A failing
  service trips only its breaker → fast **503** on that service's routes; the
  gateway's `/health` and other routes stay up.
- A single catch-all route under `/api/v1` dispatches by the first path segment,
  so collection roots (`POST /api/v1/jobs`) and sub-paths
  (`GET /api/v1/jobs/{id}`) both route correctly.
- Redis-backed rate limiting that **fails open** if Redis is unavailable.

## 9. Shared library (`libs/smarthire_common`)

`config` (base settings + key loading) · `database` (async engine/session/Base
factories) · `security` (RS256 sign/verify, `CurrentIdentity`, `require_role`,
Argon2) · `events` (Kafka producer/consumer, `EventEnvelope`, topic + type
constants) · `enums` (`Role`) · `pagination` · `exceptions` · `logging`.

## 10. Repository layout (monorepo, uv workspace)

```
smarthire/
├── libs/smarthire_common/          # shared library (installed into the venv)
├── services/{gateway,auth,candidates,jobs,applications}/
│       app/…  migrations/  tests/  Dockerfile  pyproject.toml  .env.example
├── keys/                           # dev RS256 keypair (gitignored)
├── scripts/generate-keys.sh
├── docker-compose.yml
└── pyproject.toml                  # workspace root (package = false)
```

`package = false` on the root and services: they run from source (local `app/`),
so the same top-level `app` package name in each service doesn't collide in the
shared venv; only `smarthire_common` is installed as an importable package.

## 11. Key decisions & trade-offs

- **Monorepo, not polyrepo** — atomic cross-service commits (e.g. an event-schema
  change touches producer + consumers in one PR), one `docker compose`, shared
  library without version churn. Repo layout ≠ deployment coupling: each service
  still deploys independently.
- **DB-per-service + events over sync calls** — maximum isolation; the cost is
  eventual consistency and read-model duplication.
- **RS256 over shared-secret HS256** — no shared secret; verification survives
  auth downtime.
- **Temporal for publishing** — durable, retriable, observable long-running work.

## 12. Roadmap

| Week | Focus | Status |
| --- | --- | --- |
| 1 | Foundation + job/candidate management | ✅ (services) |
| 2 | Application workflow + Temporal publishing | ✅ (services) |
| — | Microservices decomposition (fault isolation) | ✅ |
| 3 | Background workers (`scoring`/`notifications`/`analytics`) + observability (OTel/Prometheus/Grafana/Jaeger) | ✅ (see [week-3-implementation.md](week-3-implementation.md)) |
| 4 | Embeddings + semantic search | planned (`search` service, vector DB) |
| 5 | AI assistant + recommendations | planned (`ai-assistant` service, LangGraph) |

New Week 3–5 capabilities land as **new services** consuming existing events —
without modifying the current ones, which is the payoff of the event-driven split.

**Next phase focus:** hardening the async backbone — **event delivery, retry
handling, outage recovery and observability** (OTel/Prometheus/Jaeger).
(Ownership checks alongside roles are now implemented — see
[§5](#5-authentication--authorization-rs256).)

## 13. Sequence diagrams

### 13.1 Job publishing (async, via Temporal)

```mermaid
sequenceDiagram
  autonumber
  participant R as Recruiter
  participant G as Gateway
  participant J as jobs
  participant T as Temporal
  participant W as jobs-worker
  participant K as Kafka
  R->>G: POST /api/v1/jobs/{id}/publish
  G->>J: proxy (recruiter role)
  J->>J: status = processing (committed)
  J->>T: start JobPublishingWorkflow(job_id)
  J-->>G: 202 Accepted (processing)
  G-->>R: 202 Accepted
  T->>W: breakdown_job
  T->>W: extract_job_skills_keywords
  T->>W: mark_job_ready
  W->>J: (writes jobs-db) status = ready
  W->>K: publish job.upserted(ready)
  Note over T,W: any step fails → retried; exhausted → mark_job_failed (never a half-written "ready")
```

### 13.2 Apply — resilient while the jobs service is DOWN

```mermaid
sequenceDiagram
  autonumber
  participant C as Candidate
  participant G as Gateway
  participant A as applications
  participant DB as applications-db (read-models)
  Note over G: jobs service is DOWN
  C->>G: POST /api/v1/applications {job_id, candidate_id}
  G->>A: proxy (candidate role)
  A->>DB: eligibility via local job_refs + candidate_refs
  DB-->>A: job READY, candidate exists
  A->>A: duplicate / limit checks
  A-->>G: 201 applied
  G-->>C: 201 applied
  Note over C,DB: no call to the jobs service — read-models (fed earlier by Kafka) make apply independent
```

### 13.3 Gateway fault isolation (a downstream is down)

```mermaid
sequenceDiagram
  autonumber
  participant U as Client
  participant G as Gateway
  participant X as jobs (down)
  U->>G: GET /api/v1/jobs
  G->>X: forward (via jobs breaker)
  X--xG: connection refused
  G-->>U: 503 (fast) — breaker records failure
  Note over G: after N failures the breaker OPENS → subsequent /jobs calls 503 immediately;<br/>/health and other services' routes stay 200
```
