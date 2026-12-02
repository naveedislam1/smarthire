"""Search test fixtures: ephemeral RS256 keys, in-memory Qdrant, fake embedder.

Tests NEVER download a model or reach a running Qdrant:
  * ``app.embedder.get_embedder`` is monkeypatched to a deterministic
    :class:`FakeEmbedder` (bag-of-words hashing — no fastembed, no ONNX).
  * ``app.vectorstore.get_client`` is monkeypatched to a shared in-memory
    ``QdrantClient(location=":memory:")`` (no network).
"""

import hashlib
import math
import os
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIVATE_PEM = _key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
_PUBLIC_PEM = (
    _key.public_key()
    .public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    .decode()
)
os.environ["JWT_PUBLIC_KEY"] = _PUBLIC_PEM

from collections.abc import AsyncGenerator  # noqa: E402

import app.embedder as embedder_module  # noqa: E402
import app.vectorstore as vectorstore_module  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from app.config import settings  # noqa: E402
from app.dependencies import get_client_dep, get_embedder_dep  # noqa: E402
from app.main import create_app  # noqa: E402
from app.vectorstore import ensure_collections  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from qdrant_client import QdrantClient  # noqa: E402
from smarthire_common.security import create_access_token  # noqa: E402


class FakeEmbedder:
    """Deterministic embedder: hash words into a fixed-size normalized vector.

    Same text -> same vector; texts that share words have overlapping non-zero
    dimensions, so their cosine similarity is higher. No model, no network.
    """

    def __init__(self, size: int) -> None:
        self.size = size

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.size
        for word in text.lower().split():
            digest = hashlib.md5(word.encode()).hexdigest()
            idx = int(digest, 16) % self.size
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


def make_token(role: str, subject: str | None = None) -> str:
    return create_access_token(
        subject=subject or str(uuid.uuid4()),
        role=role,
        private_key=_PRIVATE_PEM,
        algorithm="RS256",
        expires_minutes=15,
    )


@pytest.fixture
def fake_embedder() -> FakeEmbedder:
    return FakeEmbedder(settings.vector_size)


@pytest.fixture
def qdrant_client(monkeypatch, fake_embedder) -> QdrantClient:
    """A fresh shared in-memory Qdrant client per test (collections ensured).

    Patches the module-level getters so both the consumer and the API resolve
    to this same client / fake embedder.
    """
    client = QdrantClient(location=":memory:")
    ensure_collections(client)
    monkeypatch.setattr(vectorstore_module, "get_client", lambda: client)
    monkeypatch.setattr(embedder_module, "get_embedder", lambda: fake_embedder)
    return client


@pytest_asyncio.fixture
async def client(qdrant_client, fake_embedder) -> AsyncGenerator[AsyncClient, None]:
    app = create_app()
    app.dependency_overrides[get_client_dep] = lambda: qdrant_client
    app.dependency_overrides[get_embedder_dep] = lambda: fake_embedder

    # Skip the app lifespan (no Kafka / Qdrant server in tests).
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
def candidate_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token('candidate')}"}


@pytest.fixture
def recruiter_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token('recruiter')}"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
