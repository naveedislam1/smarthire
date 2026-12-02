# SmartHire — Product Requirements Document

**Product:** SmartHire — Intelligent Workforce Orchestration & Recruitment Platform
**Scope:** Part A (core hiring platform) · Part B (semantic search + AI assistant)
**Status:** Part A complete · Part B in progress (weeks 4–5)

---

## 1. Problem and goals

Recruiting teams juggle job postings, candidate data and multi-stage hiring
pipelines across disconnected tools. Hiring spikes (a popular role, a campus
drive) overload manual processes, and a failure in one tool (email, scoring)
easily leaves the rest inconsistent.

**Goals**

| # | Goal | Measured by |
|---|------|-------------|
| G1 | Run the full job lifecycle in one system | Draft → processing → ready → closed, with every transition auditable |
| G2 | Move candidates through each job's own pipeline | Per-job stages, eligibility rules, notes, interviews, decisions with reasons |
| G3 | Do the slow work in the background, reliably | Publishing, scoring, email and analytics never block a request and never lose an event |
| G4 | Absorb hiring spikes | Stateless services, partitioned Kafka topics, horizontally scalable consumers; load test |
| G5 | Contain failures | One service or dependency down ≠ platform down; data stays consistent |
| G6 | See what the system is doing | Logs, metrics and traces for workflows, pipelines and background tasks |

**Non-goals (Part A):** payroll/onboarding after hire, calendar integration,
multi-tenant organisations (see `docs/09-multi-tenancy-plan.md` for a later plan).

## 2. Users and roles

| Role | Can |
|------|-----|
| **Recruiter** | Create, edit, publish and close *their own* jobs; review applications and scores *for their own jobs*; move candidates through stages; take notes; schedule interviews; read analytics |
| **Candidate** | Maintain a profile and resume; browse and search *published* jobs; apply; withdraw; see their own applications, interviews (without internal feedback), scores and notifications |

Every request carries an RS256 JWT; each service checks the role **and**
ownership (a candidate's record is keyed by their user id; jobs carry their
recruiter).

## 3. Key use cases

| ID | Actor | Use case | Outcome |
|----|-------|----------|---------|
| UC1 | Recruiter | Create a job (text or uploaded PDF/DOCX description), with required/mandatory skills, minimum experience and its own hiring stages | Job saved as draft |
| UC2 | Recruiter | Publish a job | Temporal workflow extracts keywords and builds a breakdown, then marks it ready; failure → `failed`, visible in analytics |
| UC3 | Recruiter | Edit a live job | Content changes re-run the publishing workflow; other recruiters get 403 |
| UC4 | Candidate | Register, build a profile, upload a resume | Resume parsed; skills and experience merged into the profile |
| UC5 | Candidate | Search published jobs (text, skill, location, type) | Drafts never visible to candidates |
| UC6 | Candidate | Apply to a job | Eligibility checked (mandatory skills, experience); one active application per job; confirmation email |
| UC7 | System | Score an application | Skills-match score computed asynchronously; recomputed when the candidate's or job's skills change |
| UC8 | Recruiter | Move an application through the job's stages, record decisions with reasons | Allowed transitions only; history kept; candidate emailed |
| UC9 | Recruiter | Add notes, schedule interviews, record outcomes and ratings | Candidate sees the schedule, not the feedback |
| UC10 | Recruiter | View hiring analytics and an entity's event timeline | Metrics (time-to-hire, conversion, most-applied jobs, failures) and raw history |
| UC11 | Operator | Diagnose and recover failed background work | Dead-lettered events visible in analytics/Grafana; replay tool re-publishes them |
| UC12 | Recruiter / Candidate (Part B) | Semantic job/candidate search and an AI hiring assistant | See `docs/week-5-*.md` |

## 4. Functional requirements

| ID | Requirement |
|----|-------------|
| FR1 | Auth: register, login (OAuth2 password), refresh, `me`; roles recruiter/candidate |
| FR2 | Jobs: CRUD, owner-only changes, publish via Temporal, description upload (PDF/DOCX/TXT ≤ 5 MB), search/filter, candidate visibility limited to published jobs |
| FR3 | Candidates: profile, resume upload/download, skills/experience extraction |
| FR4 | Applications: apply with eligibility rules, per-job pipeline, allowed-transition checks, withdraw, decision notes, recruiter notes, interview rounds |
| FR5 | Scoring: async skills-match score per application, rescoring on skill changes, `application.scored` event |
| FR6 | Notifications: in-app record + email for each application/interview event, deduplicated per event, delivered by a Celery worker over RabbitMQ with retries |
| FR7 | Analytics: fact tables for metrics; raw event store (MongoDB) for timelines; system-error tracking from the dead-letter topic |
| FR8 | Gateway: single entry point, rate limiting (Redis), per-upstream circuit breakers |
| FR9 | Events: versioned JSON contracts per event type, validated on publish and registered in the Schema Registry |

## 5. Non-functional requirements

| ID | Category | Requirement | How it is met |
|----|----------|-------------|---------------|
| NFR1 | Consistency | State change and its event commit atomically | Transactional outbox in every producing service |
| NFR2 | Reliability | No event lost on consumer failure | Manual offset commits, retries with backoff, dead-letter topic, replay tool |
| NFR3 | Idempotency | Redelivery never duplicates effects | Upserts by id; notifications and analytics dedupe on `event_id` |
| NFR4 | Fault isolation | A failing service/dependency degrades only its feature | Database per service, async integration, gateway circuit breakers, fail-soft producers |
| NFR5 | Scalability | Handle hiring spikes | Stateless APIs; 6 partitions per topic keyed by aggregate id (order per entity, parallel across entities); scalable consumer groups and Celery workers; `scripts/load_test.py` |
| NFR6 | Observability | Logs, metrics, traces for workflows, pipelines, background tasks | OpenTelemetry traces across HTTP → outbox → Kafka → consumers and Temporal; Prometheus metrics (HTTP, outbox, consumers, workflows); Grafana dashboards; Jaeger |
| NFR7 | Security | Least privilege | RS256 JWT (public key only in services), role + ownership checks, recruiter scoping of applications/scores |
| NFR8 | Contract safety | Producers cannot break consumers | JSON Schema per event, enforced at publish; registry with BACKWARD compatibility |
| NFR9 | Maintainability | Clean layering, tested | Router → service → repository per service; shared library; per-package tests; CI (lint, tests, migrations, contracts, image build) |
| NFR10 | Performance | Interactive APIs stay fast under load | Slow work (parsing, scoring, email, analytics) off the request path; target p95 < 300 ms for apply at 50 concurrent users (measured with the load test) |

## 6. Architecture summary

Eight FastAPI services behind a gateway, each with its own PostgreSQL database:
auth, candidates, jobs (+ Temporal worker), applications, scoring,
notifications (+ Celery worker), analytics, gateway. Integration is through
Kafka domain events (outbox → relay → topic → idempotent consumers). See
[architecture.md](architecture.md) and [microservices.md](microservices.md).

| Brief's tech stack | Used for |
|--------------------|----------|
| Python, FastAPI | All services |
| PostgreSQL | One database per service |
| NoSQL DB | MongoDB — analytics raw event store / timelines |
| Redis | Gateway rate limiting |
| Celery + RabbitMQ | Notification email delivery with retries |
| Kafka + Schema Registry | Domain events; JSON Schema contracts |
| Temporal | Job publishing workflow |
| Prometheus, Grafana, Jaeger, OpenTelemetry | Metrics, dashboards, traces |
| Docker, Docker Compose | Local platform; CI builds images |

## 7. Timeline and milestones

| Week | Milestone | Deliverables | Status |
|------|-----------|--------------|--------|
| 1 | Foundation | Auth (RS256), jobs and candidates CRUD, PostgreSQL + Alembic, Docker Compose | ✅ |
| 2 | Workflows | Applications pipeline, Temporal job publishing, Kafka events, microservice split, gateway | ✅ |
| 3 | Background work + observability | Scoring, notifications, analytics, outbox, DLQ, OpenTelemetry/Prometheus/Grafana/Jaeger, resume/description parsing, per-job pipelines, interviews | ✅ |
| 3+ | Gap closure | Recruiter ownership/scoping, job search, rescoring, Schema Registry, Celery+RabbitMQ, MongoDB, partitions, load test, DLQ replay, CI, PRD | ✅ |
| 4 | Semantic search (Part B) | Embeddings, vector search over jobs/candidates | In progress |
| 5 | AI assistant (Part B) | LangGraph agent on Claude, tool use over platform APIs | In progress |

## 8. Traceability — features to deliverables

| Requirement | Code | Tests | Docs |
|-------------|------|-------|------|
| FR1 Auth | `services/auth` | `services/auth/tests` | week-1-2-flows.md |
| FR2 Jobs, ownership, search, visibility | `services/jobs/app/{service,repository,router}.py` | `services/jobs/tests/test_jobs_api.py` | week-3-implementation.md §6–7 |
| FR2 Publishing workflow | `services/jobs/app/publishing/` | `services/jobs/tests/test_workflow.py` | week-2-implementation.md |
| FR3 Resume parsing | `libs/smarthire_common/.../documents.py`, `services/candidates` | `test_documents.py`, candidates tests | week-3-implementation.md §6 |
| FR4 Pipeline, eligibility, notes, interviews, recruiter scoping | `services/applications/app/service.py` | `services/applications/tests/test_pipeline.py` | week-3-implementation.md §6–7 |
| FR5 Scoring + rescoring | `services/scoring/app/consumers.py` | `services/scoring/tests/test_consumers.py` | week-3-implementation.md §1, §7 |
| FR6 Notifications + Celery | `services/notifications/app/{consumers,tasks}.py` | `test_consumers.py`, `test_tasks.py` | week-3-implementation.md §7 |
| FR7 Analytics + MongoDB | `services/analytics/app/{consumers,event_store}.py` | `test_consumers.py`, `test_event_store.py` | week-3-implementation.md §7 |
| FR8 Gateway | `services/gateway` | `services/gateway/tests` | microservices.md |
| FR9 Contracts + registry | `libs/smarthire_common/.../events/schemas.py` | `test_schemas.py` | week-3-implementation.md §7 |
| NFR1–3 Outbox, DLQ, replay | `events/{outbox,consumer,replay}.py` | `test_consumer.py`, `test_replay.py` | week-3-implementation.md §6–7 |
| NFR5 Scalability | `docker-compose.yml` (partitions), `events/producer.py` (keys), `scripts/load_test.py` | `test_replay.py` (keys) | week-3-implementation.md §7 |
| NFR6 Observability | `smarthire_common/{observability,metrics}.py`, `events/tracing.py`, `observability/` | `test_consumer.py` | week-3-implementation.md §4 |
| NFR9 CI | `.github/workflows/ci.yml` | — | README |
| API collection | `docs/SmartHire.postman_collection.json` | — | — |
