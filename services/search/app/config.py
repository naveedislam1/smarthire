"""Search service settings.

The search service has NO SQL database — Qdrant is the only store (vectors +
payload). Embeddings are produced locally (fastembed / ONNX), so there is no
external embedding API to configure either.
"""

from functools import lru_cache

from smarthire_common.config import BaseServiceSettings


class SearchSettings(BaseServiceSettings):
    service_name: str = "smarthire-search"
    qdrant_url: str = "http://localhost:6333"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    vector_size: int = 384


@lru_cache
def get_settings() -> SearchSettings:
    return SearchSettings()


settings = get_settings()
