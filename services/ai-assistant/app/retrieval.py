"""Semantic candidate retrieval over the search service's Qdrant index.

Design choice: the assistant queries Qdrant **directly and read-only** (the
``candidates`` collection the search service maintains), embedding the query
with the **same** local model (fastembed ``BAAI/bge-small-en-v1.5``). It does not
call the search service's HTTP API because that API is user-facing and
token-gated, while the assistant's background worker runs shortlists long after
the recruiter's request (and its short-lived JWT) is gone. The search service
stays the only writer of the index; the contract shared with it is the
collection name, the vector model and the payload ``{id, headline, skills}``.

Retrieval is best-effort: if Qdrant is down or the collection is missing the
retriever returns nothing and ranking falls back to the read-model skills match
(fault isolation — the assistant still answers).
"""

from __future__ import annotations

from typing import Protocol

from opentelemetry import trace
from smarthire_common.logging import get_logger

from app.config import settings

logger = get_logger(__name__)
tracer = trace.get_tracer("smarthire.ai_assistant.retrieval")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedEmbedder:
    """Lazy fastembed embedder (no model download at import time)."""

    def __init__(self, model_name: str | None = None) -> None:
        self._model_name = model_name or settings.embedding_model
        self._model = None

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self._model_name)
        return [list(v) for v in self._model.embed(texts)]


class CandidateRetriever(Protocol):
    async def search(self, text: str, limit: int) -> dict[str, float]:
        """Return ``{candidate_id: similarity}`` for the closest candidates."""
        ...


class QdrantCandidateRetriever:
    def __init__(self, client=None, embedder: Embedder | None = None) -> None:
        self._client = client
        self._embedder = embedder

    def _get_client(self):
        if self._client is None:
            from qdrant_client import QdrantClient

            self._client = QdrantClient(url=settings.qdrant_url, timeout=5)
        return self._client

    def _search_sync(self, text: str, limit: int) -> dict[str, float]:
        embedder = self._embedder or FastEmbedEmbedder()
        self._embedder = embedder
        vector = embedder.embed([text])[0]
        response = self._get_client().query_points(
            collection_name=settings.qdrant_candidates_collection, query=vector, limit=limit
        )
        return {
            str((hit.payload or {}).get("id", hit.id)): float(hit.score)
            for hit in response.points
        }

    async def search(self, text: str, limit: int) -> dict[str, float]:
        import asyncio

        with tracer.start_as_current_span("retrieval.qdrant_search") as span:
            span.set_attribute("db.system", "qdrant")
            span.set_attribute("smarthire.retrieval.limit", limit)
            if not settings.retrieval_enabled or not text.strip():
                return {}
            try:
                # Embedding + Qdrant client are sync: keep them off the event loop.
                hits = await asyncio.to_thread(self._search_sync, text, limit)
            except Exception as exc:  # degrade to skills-only ranking
                logger.warning("Semantic retrieval unavailable, using skills match only: %s", exc)
                span.record_exception(exc)
                span.set_attribute("smarthire.retrieval.degraded", True)
                return {}
            span.set_attribute("smarthire.retrieval.hits", len(hits))
            return hits


class NullRetriever:
    """No semantic retrieval (skills-match ranking only)."""

    async def search(self, text: str, limit: int) -> dict[str, float]:
        return {}


_retriever: CandidateRetriever | None = None


def get_retriever() -> CandidateRetriever:
    global _retriever
    if _retriever is None:
        _retriever = QdrantCandidateRetriever()
    return _retriever
