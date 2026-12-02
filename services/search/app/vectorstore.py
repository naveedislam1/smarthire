"""Thin wrapper around Qdrant — the only store for the search service.

Both collections (``jobs`` and ``candidates``) hold the embedding vector plus a
small payload used to render results without a round-trip to the owning service.
Point ids are the entity UUID strings directly (Qdrant accepts int or UUID str).
"""

from __future__ import annotations

from typing import Any

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from smarthire_common.exceptions import ServiceUnavailableError
from smarthire_common.logging import get_logger

from app.config import settings

logger = get_logger(__name__)

COLLECTION_JOBS = "jobs"
COLLECTION_CANDIDATES = "candidates"

_client: QdrantClient | None = None


def get_client() -> QdrantClient:
    """Module-level Qdrant client singleton (overridable in tests)."""
    global _client
    if _client is None:
        _client = QdrantClient(url=settings.qdrant_url)
    return _client


def ensure_collections(client: QdrantClient | None = None) -> None:
    """Create the ``jobs`` and ``candidates`` collections if missing (idempotent)."""
    client = client or get_client()
    existing = {c.name for c in client.get_collections().collections}
    for name in (COLLECTION_JOBS, COLLECTION_CANDIDATES):
        if name not in existing:
            client.create_collection(
                collection_name=name,
                vectors_config=VectorParams(size=settings.vector_size, distance=Distance.COSINE),
            )


def upsert(
    collection: str,
    point_id: str,
    vector: list[float],
    payload: dict[str, Any],
    client: QdrantClient | None = None,
) -> None:
    client = client or get_client()
    client.upsert(
        collection_name=collection,
        points=[PointStruct(id=point_id, vector=vector, payload=payload)],
    )


def delete(collection: str, point_id: str, client: QdrantClient | None = None) -> None:
    client = client or get_client()
    client.delete(collection_name=collection, points_selector=[point_id])


def search(
    collection: str,
    vector: list[float],
    limit: int,
    client: QdrantClient | None = None,
) -> list[dict[str, Any]]:
    client = client or get_client()
    try:
        response = client.query_points(collection_name=collection, query=vector, limit=limit)
    except Exception as exc:  # vector DB down / unreachable / collection missing
        logger.warning("Vector search failed on %s: %s", collection, exc)
        raise ServiceUnavailableError("Search is temporarily unavailable.") from exc
    return [
        {"id": hit.id, "score": hit.score, "payload": hit.payload or {}} for hit in response.points
    ]
