# Week 3 — Background workers + Analytics + Observability (Part A complete)

Week 3 finishes **Part A**: the event-triggered background tasks the brief calls
for (scoring, notifications, analytics) and full observability. Everything is
built on the existing **event-driven** backbone — three new services that
*consume* existing events, plus one cross-cutting observability layer — so no
existing service's request path changed.

## 0. Event delivery & payloads

Domain events are published through the transactional outbox:
`smarthire_common.events.stage_and_commit(session, topic, envelope)` stages the
event and commits it in the producing service's database; a background relay then
publishes pending rows to Kafka. A regression test (`services/auth/tests`)
asserts the outbox row is persisted.

Event payloads carry enough state for downstream consumers to act without
calling back into the producing service:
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

Terminal consumer of `application.*` (plus `user.registered` / `candidate.upserted`
for a `contacts` read-model of email addresses). Records a `Notification` per
event and **emails it** — via SMTP in docker-compose (Mailpit catches every email,
inbox at http://localhost:8025), or only logs it (`NOTIFICATION_CHANNEL=log`, the
default outside compose). Events: application received, stage changed, withdrawn,
interview scheduled / updated. A notification is keyed by the event's `event_id`
(unique), so a redelivered event never sends a second email; `email_status`
(`pending` → `sent` / `no_address` / `disabled`) lets a retry resend only an email
that never went out. API: `GET /api/v1/notifications` (candidates see only their
own; recruiters any). No outbox (emits nothing).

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
| system errors | `system_error_facts` — events dead-lettered after retries, total and per consumer (`system_errors`, `system_errors_by_consumer`) |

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

## 6. Reliability, workflow and domain gaps closed

A requirements review against the Part A brief found these gaps; each is now
handled and covered by tests.

**Background tasks are recoverable (`smarthire_common/events/consumer.py`).**
Kafka offsets are committed manually, only after a message is handled. A failing
handler is retried with exponential backoff (4 attempts); if it still fails, or
the message is unreadable, it is published to `dead-letter-events` as a
`system.dead_lettered` event carrying the original event and the error, so it can
be inspected and replayed. If even that publish fails, the offset stays
uncommitted and the same message is retried — nothing is silently dropped.
Consumers fetch small batches and handle one message at a time, so an overloaded
downstream shows up as consumer lag instead of unbounded memory (backpressure).

**State and event commit together.** Repositories `flush` instead of `commit`; the
service's `stage_and_commit` then commits the state change and its outbox row in
one transaction (auth, candidates, jobs incl. the Temporal activities,
applications). Before, a crash between two commits could lose the event.

**Observability of background work.**
- *Traces*: each event carries the W3C trace context of the request that produced
  it (`EventEnvelope.trace`, captured when staged in the outbox). The outbox
  relay's publish and every consumer's handling are spans in that same trace; the
  Temporal client and worker use OpenTelemetry's Temporal interceptor, so
  `POST /jobs/{id}/publish` → workflow → activities → `job.upserted` → consumers
  is one trace in Jaeger.
- *Metrics* (`smarthire_common/metrics.py`, served on every `/metrics`; the worker
  serves them on :9464): events handled by outcome, handler failures,
  dead-lettered events, handling time, outbox published/failed, workflow runs
  (ready/failed) and activity failures. The Grafana dashboard has a
  "Background work" row for them.

**Resume upload and parsing (candidates).** `PUT /candidates/{id}/resume`
(multipart; PDF, DOCX or TXT, max 5 MB) stores the file and extracts its text,
skills and years of experience (`smarthire_common/documents.py`). Skills are
merged into the profile and experience fills a blank profile field; the updated
profile is published, so **scoring now uses resume-derived skills** and
eligibility uses the experience. `GET /candidates/{id}/resume` downloads it (owner
or recruiters).

**Job descriptions from a file (jobs).** `PUT /jobs/{id}/description-file` sets
the description from an uploaded PDF/DOCX/TXT.

**Editing a published job re-runs the publishing workflow.** Changing the title,
description or required skills of a `published`/`ready` job moves it back to
`processing` and starts the workflow again, so derived skills, keywords and the
requirements/responsibilities/benefits breakdown never go stale. If the workflow
cannot be started, the job is marked `failed` (503) instead of being stuck in
`processing`.

**Job-specific hiring stages (jobs + applications).** A job's `hiring_stages` is
validated against `screening`, `interview` and `offer`, and kept in that order. The
applications service enforces the job's own pipeline:
`applied → <the job's stages> → hired`, one step at a time, with `rejected`
possible from any active stage.

**Job-specific eligibility.** Jobs can set `min_experience_years` and
`mandatory_skills`; applying checks them against the candidate read-model (skills
and experience now travel in `candidate.upserted`).

**Recruiter notes, decisions and interviews (applications).**
- `PATCH /applications/{id}/stage` takes an optional `note`; every stage-history
  entry records who moved it and why, which is how a hire/reject decision is kept.
- `POST|GET /applications/{id}/notes` — recruiter-only notes.
- `POST /applications/{id}/interviews` schedules a round (only in the interview
  stage); `PATCH …/interviews/{interview_id}` reschedules or records the outcome
  (`completed` / `cancelled` / `no_show`), feedback and a 1–5 rating;
  `GET …/interviews` shows the candidate their schedule without feedback. Scheduling
  and status changes emit `application.interview_scheduled` / `_updated`, which
  notifications emails.

## 7. Remaining gaps closed (ownership, scale, tech stack)

**Ownership and visibility**
- Jobs: only the recruiter who created a job can edit, publish, delete it or
  replace its description file (others get 403). Candidates only ever see
  `ready`/`published` jobs — drafts are hidden from lists and return 404 by id.
- Job search: `GET /api/v1/jobs?q=&skill=&location=&employment_type=&mine=true`
  (`skill` matches whole list entries, so `go` does not match `django`).
- `job.upserted` now carries `recruiter_id`, `location`, `employment_type`. The
  applications and scoring read-models store the owner, so a recruiter only sees
  and acts on applications, notes, interviews and scores **for their own jobs**.
  Jobs whose owner is unknown (events from before this change) stay visible.

**Scoring**
- When a candidate's skills (profile edit or resume upload) or a job's required
  skills change, every existing score for that candidate/job is recomputed and
  re-announced (`application.scored` with `rescored: true`). Unchanged inputs
  emit nothing. Jobs with no required skills are scored against the keywords
  the publishing workflow extracted.

**Scale**
- Kafka topics have 6 partitions (`kafka-init` creates them); every message is
  keyed by its aggregate id, so each job/candidate/application keeps its order
  while different ones are processed in parallel by up to 6 consumers per group.
- `scripts/load_test.py` — N candidates apply concurrently through the gateway;
  reports throughput, p50/p95/p99, status codes and how long until every
  application is scored (end-to-end event lag).

**Recovery**
- `python -m smarthire_common.events.replay` reads `dead-letter-events`, filters
  by consumer group / event type / time, and re-publishes the original events
  (same `event_id`) to their topics. Dry run by default; `--execute` sends.

**Tech stack items previously deferred**
- **Schema Registry.** `smarthire_common/events/schemas.py` holds a JSON Schema
  per event type. `stage_event` validates every event before it is written to the
  outbox, so a contract break fails the request (and the tests) instead of a
  consumer. `schema-init` registers all schemas with the Confluent Schema
  Registry (subject `<topic>-<type>`, BACKWARD compatibility); `... schemas
  export contracts/` writes them as files (CI artifact).
- **Celery + RabbitMQ.** With `EMAIL_DELIVERY=celery` (compose default) the
  notifications consumer records the notification and queues
  `notifications.deliver` on RabbitMQ; `notifications-worker` sends it with
  exponential backoff, `acks_late`, and marks it `failed` after the last retry.
  Slow SMTP no longer holds up Kafka consumption. `inline` mode remains for tests.
- **NoSQL (MongoDB).** Analytics stores every event it consumes in MongoDB
  (`_id` = event id, so redelivery is a no-op; indexed by the entity ids it
  mentions). `GET /api/v1/analytics/timeline/{id}` returns everything that
  happened to a job, candidate or application; `GET /api/v1/analytics/events/counts`
  counts events by type.

**Process**
- `docs/PRD.md` — use cases, functional/non-functional requirements, milestones,
  traceability. `.github/workflows/ci.yml` — ruff, every package's tests,
  offline migrations, contract export, compose validation and image build.
  Postman collection extended with every new endpoint.

## Run & verify

```bash
./scripts/generate-keys.sh
docker compose up --build          # services + DBs + kafka/schema-registry + rabbitmq + mongo + temporal + obs
# apply migrations per service (compose does not auto-migrate) — see microservices.md
```
- Register recruiter + candidate, create+publish a job, apply → then:
  `GET /api/v1/scores/{app_id}`, `GET /api/v1/notifications`,
  `GET /api/v1/analytics/metrics`.
- Jaeger :16686 (traces) · Prometheus :9090 · Grafana :3000 · Mailpit :8025 (emails)
  · RabbitMQ :15672 · Schema Registry :8081 (`/subjects`).
- Load test: `uv run python scripts/load_test.py --candidates 200 --concurrency 50`.

## Deferred
Nothing from the Part A brief. Kafka runs a single broker in compose
(replication factor 1); production would run 3 brokers with RF 3.
