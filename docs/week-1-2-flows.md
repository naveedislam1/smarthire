# SmartHire — Week 1 & 2 Flows (complete)

Everything delivered in Weeks 1–2, and exactly where it runs. Originally built as
a monolith, these capabilities now run across five services (see
[architecture.md](architecture.md)); this doc is the current, live behaviour.

- [Deliverables → service map](#deliverables--service-map)
- [Week 1 — Foundation + Core Management](#week-1--foundation--core-management)
  - [1.1 Authentication & RBAC](#11-authentication--rbac-auth)
  - [1.2 Candidate management](#12-candidate-management-candidates)
  - [1.3 Job management](#13-job-management-jobs)
- [Week 2 — Application Workflow + Publishing](#week-2--application-workflow--publishing)
  - [2.1 Job publishing pipeline](#21-job-publishing-pipeline-jobs--temporal)
  - [2.2 Candidate application workflow](#22-candidate-application-workflow-applications)
- [End-to-end journey](#end-to-end-journey-week-1--week-2)

## Deliverables → service map

| Week | Capability | Service | DB tables |
| --- | --- | --- | --- |
| 1 | Auth + roles (RBAC) | auth | `users` |
| 1 | Candidate registration + profiles | candidates | `candidates`, `candidate_profiles` |
| 1 | Job management (CRUD) + basic posting | jobs | `jobs` |
| 2 | Job publishing pipeline (Temporal) | jobs (+ worker) | `jobs` (status, `structured_content`, `extracted_keywords`) |
| 2 | Candidate application workflow | applications | `applications`, `job_refs`, `candidate_refs` |

All requests enter through the **gateway** (`:8080`). Auth is **RS256 JWT**:
`auth` signs, every service verifies with the public key.

---

# Week 1 — Foundation + Core Management

## 1.1 Authentication & RBAC (auth)

```mermaid
sequenceDiagram
  autonumber
  participant U as User
  participant G as Gateway
  participant A as auth
  participant S as any service
  U->>G: POST /api/v1/auth/register {email, password, role}
  G->>A: proxy
  A->>A: Argon2-hash password, insert user (409 if email exists)
  U->>G: POST /api/v1/auth/login (form)
  G->>A: proxy
  A-->>U: access + refresh JWT (signed with private key)
  U->>G: any request + Authorization: Bearer <access>
  G->>S: proxy (forwards the token)
  S->>S: verify JWT with public key → require_role(...)
  Note over S: auth NOT called at verify time (stateless); refresh via POST /auth/refresh
```

- Roles: **recruiter** and **candidate**. `require_role(...)` guards each route.
- Access token ~15 min, refresh ~7 days; `GET /auth/me` returns the current user.

## 1.2 Candidate management (candidates)

```mermaid
flowchart TD
  R1["POST /candidates (auth)"] --> R2{"email already exists?"}
  R2 -- yes --> R2e["409 duplicate"]
  R2 -- no --> R3["insert candidate + commit"] --> R4["stage candidate.upserted in outbox"]
  U1["PATCH /candidates/{id}"] --> U2["update + commit"] --> U3["stage candidate.upserted in outbox"]
  P1["PUT /candidates/{id}/profile"] --> P2["create-or-update the 1:1 profile"]
  D1["DELETE /candidates/{id}"] --> D2["delete (cascades profile) + commit"] --> D3["stage candidate.deleted in outbox"]
  L1["GET /candidates (recruiter) · GET /candidates/{id} · GET .../profile"]
```

- `candidates` stores the canonical record; the outbox row is committed in the
  same DB transaction, then the relay publishes the `candidate.*` envelope to Kafka.

## 1.3 Job management (jobs)

```mermaid
flowchart TD
  J1["POST /jobs (recruiter)"] --> J2["insert job, status=draft, recruiter_id from token + commit"] --> J3["stage job.upserted(draft) in outbox"]
  E1["PATCH /jobs/{id} (recruiter)"] --> E2["update + commit"] --> E3["stage job.upserted in outbox"]
  G1["GET /jobs (+status_filter) · GET /jobs/{id} (auth)"]
  X1["DELETE /jobs/{id} (recruiter)"] --> X2["delete + commit"] --> X3["stage job.deleted in outbox"]
  PUB["POST /jobs/{id}/publish → see Week 2 ①"]
```

- The outbox keeps the database and event stream consistent: job mutations are
  committed atomically with their outbox entries, and the relay publishes the
  pending Kafka message later.

---

# Week 2 — Application Workflow + Publishing

## 2.1 Job publishing pipeline (jobs + Temporal)

Asynchronous: the API returns **202** immediately; a durable Temporal workflow
does the work, retrying each step; a partial failure ends as `failed`, never a
half-written `ready`.

```mermaid
flowchart TD
  P1["POST /jobs/{id}/publish (recruiter)"] --> P2{"status draft or failed?"}
  P2 -- no --> P2e["422 already processing/ready"]
  P2 -- yes --> P3["set status = processing (commit)"]
  P3 --> P4["start Temporal JobPublishingWorkflow"] --> P5["202 Accepted"]
  P4 -.runs async.-> W1["breakdown_job → structured_content"]
  W1 --> W2["extract_job_skills_keywords → skills + keywords"]
  W2 --> W3["mark_job_ready → status = ready"]
  W1 -. fails after retries .-> WF["mark_job_failed → status = failed"]
  W2 -. fails .-> WF
  W3 --> EV1["stage job.upserted(ready) in outbox"]
  WF --> EV1
```

- `mark_job_ready` and `mark_job_failed` write the DB transition and stage the
  corresponding event in the outbox, so Stage transitions remain durable even if
  Kafka is briefly unavailable.

## 2.2 Candidate application workflow (applications)

Eligibility is checked against the applications service's **local read-models**
(`job_refs` / `candidate_refs`), kept current from Kafka — so applying works even
if the jobs/candidates services are down.

```mermaid
flowchart TD
  C0["job.upserted / candidate.upserted (Kafka)"] --> C1["upsert job_refs / candidate_refs"]
  A1["POST /applications (candidate)"] --> A2{"candidate_ref exists?"}
  A2 -- no --> AErr["422 unknown candidate"]
  A2 -- yes --> A3{"job_ref exists AND status in published/ready?"}
  A3 -- no --> AErr2["422 not open"]
  A3 -- yes --> A4{"already applied? UNIQUE(job,candidate)"}
  A4 -- "yes + Idempotency-Key" --> A4i["return existing (idempotent)"]
  A4 -- yes --> A4c["409 duplicate"]
  A4 -- no --> A5{"active applications < limit?"}
  A5 -- no --> A5e["422 limit reached"]
  A5 -- yes --> A6["create application status=applied + stage_history + commit"] --> A7["stage application.created in outbox"]
  S1["PATCH /applications/{id}/stage (recruiter)"] --> S2{"valid transition?"}
  S2 -- no --> S2e["422 invalid transition"]
  S2 -- yes --> S3["update status + stage_history + commit → stage application.stage_changed in outbox"]
  Wd["POST /applications/{id}/withdraw (candidate)"] --> Wd2["status=withdrawn + commit → stage application.withdrawn in outbox"]
```

- Stage machine: `applied → screening → interview → offer → hired`, plus
  `rejected` / `withdrawn`; every move validated and appended to `stage_history`.

---

## End-to-end journey (Week 1 → Week 2)

```mermaid
sequenceDiagram
  autonumber
  participant Rec as Recruiter
  participant Cand as Candidate
  participant G as Gateway
  participant AU as auth
  participant CA as candidates
  participant JO as jobs (+Temporal)
  participant AP as applications
  participant K as Kafka

  Rec->>G: register + login (recruiter)
  G->>AU: → tokens
  Rec->>G: POST /candidates
  G->>CA: create → candidate row + outbox entry
  CA->>K: outbox relay publishes candidate.upserted
  K->>AP: upsert candidate_refs
  Rec->>G: POST /jobs  then  POST /jobs/{id}/publish
  G->>JO: create (draft) → publish (processing, 202)
  JO->>JO: Temporal: breakdown → extract → ready
  JO->>K: outbox relay publishes job.upserted(ready)
  K->>AP: upsert job_refs(ready)
  Cand->>G: register + login (candidate)
  G->>AU: → tokens
  Cand->>G: POST /applications {job_id, candidate_id}
  G->>AP: eligibility via read-models → 201 applied
  AP->>K: outbox relay publishes application.created
  Rec->>G: PATCH /applications/{id}/stage (screening → …)
  G->>AP: validated transition → outbox stage change
```

This is the complete Week 1–2 lifecycle: **auth → candidate & job management →
publish (Temporal) → apply (event-driven, fault-isolated) → progress through
stages**. See [architecture.md](architecture.md) for component diagrams and
[microservices.md](microservices.md) to run and verify it.
