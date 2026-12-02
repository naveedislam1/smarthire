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

## Run & verify

```bash
./scripts/generate-keys.sh
docker compose up --build          # 7 services + 7 DBs + kafka + temporal + obs
# apply migrations per service (compose does not auto-migrate) — see microservices.md
```
- Register recruiter + candidate, create+publish a job, apply → then:
  `GET /api/v1/scores/{app_id}`, `GET /api/v1/notifications`,
  `GET /api/v1/analytics/metrics`.
- Jaeger :16686 (traces) · Prometheus :9090 · Grafana :3000 · Mailpit :8025 (emails).

## Deferred (documented, not built)
Celery + RabbitMQ (we use Kafka-consumer services instead), NoSQL DB, Kafka
Schema Registry — events remain JSON `EventEnvelope`.
