# Week 3 — Background workers + Analytics + Observability (Part A complete)

Week 3 finishes **Part A**: the event-triggered background tasks the brief calls
for (scoring, notifications, analytics) and full observability. Everything is
built on the existing **event-driven** backbone — three new services that
*consume* existing events, plus one cross-cutting observability layer — so no
existing service's request path changed.

## 0. Foundational fix — the outbox actually delivers now

The transactional outbox had a latent bug: producers called `stage_event()`
**after** `repository.create()/save()` had already committed, so the outbox row
was added to a session that then closed **without another commit** and was rolled
back. Net effect: **no domain events were ever delivered.**

Fix: `smarthire_common.events.stage_and_commit(session, topic, envelope)` stages
the event and commits, and the candidates/jobs/applications/auth producers now use
it. A regression test (`services/auth/tests`) asserts the outbox row persists.

Event payloads were also enriched so downstream consumers need no call-backs:
- `candidate.upserted` → `{id, skills, headline, bio}`
- `job.upserted` → `{id, status, title, required_skills, extracted_keywords}`
- new: `user.registered {id, role}` (auth), `application.scored {application_id, job_id, candidate_id, score, matched_skills}` (scoring)

## 1. scoring service (:8005, `scoring-db`)

Keeps local read-models (`candidate_refs` with skills, `job_refs` with
required_skills) from `candidate.upserted` / `job.upserted`. On
`application.created` it computes a **skills-match score**:

```
matched = sorted(set(candidate.skills) ∩ set(job.required_skills))   # case-insensitive
score   = len(matched) / max(1, len(job.required_skills))
```

persists `ApplicationScore{application_id, job_id, candidate_id, score, matched_skills}`,
and emits `application.scored` via its own outbox. Idempotent (re-handling updates
the same row). API: `GET /api/v1/scores/{application_id}`, `GET /api/v1/scores`
(candidates see only their own; recruiters any). Resume-content parsing is out of
scope — scoring uses structured skills.

## 2. notifications service (:8006, `notifications-db`)

Terminal consumer of `application.*`. Records a `Notification` per candidate
(simulating email via a pluggable `LogSender`): `application.created` →
"Application received", `application.stage_changed` → status update,
`application.withdrawn` → withdrawn. API: `GET /api/v1/notifications` (candidates
see only their own; recruiters any). No outbox (emits nothing).

## 3. analytics service (:8007, `analytics-db`)

Consumes **all** topics into idempotent fact tables (dedup by `event_id` via a
`processed_events` table). `GET /api/v1/analytics/metrics` (recruiter-only)
returns every Part A §5 metric:

| Metric | Source |
| --- | --- |
| total candidates | `candidate_facts` |
| total recruiters | `user_facts` where role=recruiter |
| total jobs published | `job_facts` where status in (published, ready) |
| new applications over time | `application_facts` grouped by date |
| application-to-interview rate | reached-interview / total |
| average time to hire | avg(hired_at − created_at) |
| most applied jobs | top-5 by job_id count |
| avg applications per candidate | total / distinct candidate |
| failed workflows | `job_facts` where status=failed |

## 4. Observability (OpenTelemetry · Prometheus · Grafana · Jaeger)

`smarthire_common.observability.setup_telemetry(app, ...)` is called in every
service's `create_app()` and:
- **Traces** — instruments FastAPI + httpx + SQLAlchemy; exports OTLP/gRPC to the
  **otel-collector**, which forwards to **Jaeger** (:16686). The gateway's httpx
  instrumentation propagates W3C `traceparent`, so a request is traced end-to-end
  (gateway → service → DB).
- **Metrics** — `/metrics` on every service (prometheus-fastapi-instrumentator);
  **Prometheus** (:9090) scrapes them; **Grafana** (:3000) renders a provisioned
  overview dashboard.
- **Structured logs** — JSON lines with `trace_id`/`span_id` correlation
  (`smarthire_common.logging`).

Setup is best-effort: if the OTLP endpoint is unset (tests) or instrumentation
fails, the service still starts — observability never breaks a service.

## 5. Gateway

New per-upstream circuit breakers + routes for `scores`, `notifications`,
`analytics` (routed by first path segment).

## Run & verify

```bash
./scripts/generate-keys.sh
docker compose up --build          # 7 services + 7 DBs + kafka + temporal + obs
# apply migrations per service (compose does not auto-migrate) — see microservices.md
```
- Register recruiter + candidate, create+publish a job, apply → then:
  `GET /api/v1/scores/{app_id}`, `GET /api/v1/notifications`,
  `GET /api/v1/analytics/metrics`.
- Jaeger :16686 (traces) · Prometheus :9090 · Grafana :3000.

## Deferred (documented, not built)
Celery + RabbitMQ (we use Kafka-consumer services instead), NoSQL DB, Kafka
Schema Registry — events remain JSON `EventEnvelope`.
