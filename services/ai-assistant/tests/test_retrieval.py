"""Read-only semantic retrieval against the search service's Qdrant collection."""

import uuid

import app.retrieval as retrieval
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams


class FakeEmbedder:
    def embed(self, texts):
        return [[1.0, 0.0, 0.0] if "python" in t.lower() else [0.0, 1.0, 0.0] for t in texts]


async def test_qdrant_retriever_returns_similarities(monkeypatch) -> None:
    monkeypatch.setattr(retrieval.settings, "retrieval_enabled", True)
    client = QdrantClient(":memory:")
    client.create_collection("candidates", vectors_config=VectorParams(size=3,
                                                                      distance=Distance.COSINE))
    py, js = str(uuid.uuid4()), str(uuid.uuid4())
    client.upsert("candidates", points=[
        PointStruct(id=py, vector=[1.0, 0.0, 0.0], payload={"id": py}),
        PointStruct(id=js, vector=[0.0, 1.0, 0.0], payload={"id": js}),
    ])
    hits = await retrieval.QdrantCandidateRetriever(client, FakeEmbedder()).search(
        "Python backend", 5
    )
    assert hits[py] > 0.99 and hits[js] < 0.01


async def test_qdrant_retriever_degrades_when_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(retrieval.settings, "retrieval_enabled", True)
    client = QdrantClient(":memory:")  # no "candidates" collection → error
    hits = await retrieval.QdrantCandidateRetriever(client, FakeEmbedder()).search("x", 5)
    assert hits == {}
