"""Search service dependencies (JWT verify + injectable embedder / Qdrant client).

The embedder and Qdrant client are exposed as FastAPI dependencies that default
to the module-level singletons, so tests can override them (fake embedder +
in-memory Qdrant) without any network or model download.
"""

from qdrant_client import QdrantClient
from smarthire_common.security import build_security

from app.config import settings
from app.embedder import Embedder, get_embedder
from app.vectorstore import get_client

security = build_security(
    public_key=settings.public_key_pem(),
    algorithm=settings.jwt_algorithm,
    token_url=f"{settings.api_v1_prefix}/auth/login",
)


def get_embedder_dep() -> Embedder:
    return get_embedder()


def get_client_dep() -> QdrantClient:
    return get_client()
