# Week 4 — Semantic search (Part B start)

> This work lives on the **`week-4` branch** and is intentionally **not merged**
> to `main` yet. It builds on the Week 3 enriched events + observability.

Week 4 introduces embeddings-based **semantic search** over jobs (and candidates)
as a new `search` service backed by a **vector database (Qdrant)**.

## search service (:8008)

- **No SQL DB** — Qdrant is the only store (vectors + payload). Collections
  `jobs` and `candidates`, 384-dim, cosine distance.
- **Embeddings**: local, via **fastembed** (ONNX runtime, model
  `BAAI/bge-small-en-v1.5`) — no PyTorch, no API key, offline and reproducible.
  Hidden behind an `Embedder` protocol, so it swaps to an API provider for the
  Week 5 assistant without touching callers.
- **Ingestion (Kafka consumer, group `search`)**: consumes the Week-3 enriched
  events.
  - `job.upserted` with `status == ready` → embed `title + required_skills +
    keywords` → upsert to `jobs` (non-ready/`job.deleted` → remove).
  - `candidate.upserted` → embed `headline + bio + skills` → upsert to
    `candidates`; `candidate.deleted` → remove.
- **API** (under the gateway at `/api/v1/search`):
  - `GET /search/jobs?q=&limit=` → semantic ranked jobs `{id, title, required_skills, score}` (any authenticated user).
  - `GET /search/candidates?q=&limit=` → ranked candidates `{id, headline, skills, score}` (**recruiter-only**).
  - Empty query → 422.
- **Gateway**: new `search` upstream + breaker; routed by the `search` path segment.
- **Observability**: reuses the shared `setup_telemetry` (traces + `/metrics`).

## Why Qdrant + fastembed (recommended)

A dedicated vector DB matches the project's "each capability owns its store"
design, and fastembed is the Qdrant-native lightweight local embedder — real
semantic quality without the weight of a torch stack, and no network/API key.
`pgvector` would avoid a new container but couples search to a shared Postgres,
a weaker fit for the fault-isolated architecture.

## Run & verify

```bash
# on the week-4 branch
docker compose up --build qdrant search           # + kafka, gateway, jobs…
```
Publish a job (so `job.upserted(ready)` flows), then:
```bash
GET /api/v1/search/jobs?q=python%20backend%20engineer
```
returns the matching job ranked by semantic similarity.

## Tests
`services/search/tests` run fully offline: a deterministic bag-of-words
`FakeEmbedder` (no model download) + Qdrant in-memory mode (`:memory:`). 11 tests
cover ingestion (ready-only indexing, deletes), ranking, and auth.

## Next (Week 5, Part B)
`ai-assistant` service (LangGraph): recruiter shortlists/summaries + candidate
guidance, reusing these embeddings and swapping fastembed for an LLM provider's
embeddings/generation with streaming.
