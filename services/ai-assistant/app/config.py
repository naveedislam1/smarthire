"""AI assistant service settings.

The LLM provider is chosen at runtime: ``anthropic`` (Claude via the Anthropic
SDK; credentials come from the standard SDK resolution — ``ANTHROPIC_API_KEY``,
``ANTHROPIC_AUTH_TOKEN`` or an ``ant auth login`` profile) or ``offline`` (a
deterministic, rule-based provider used in tests and when no key is available).
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from smarthire_common.config import BaseServiceSettings


class AssistantSettings(BaseServiceSettings):
    service_name: str = "smarthire-ai-assistant"
    database_url: str = Field(
        default="postgresql+asyncpg://smarthire:smarthire@localhost:5440/assistant"
    )

    # --- LLM ---
    llm_provider: Literal["anthropic", "offline"] = "anthropic"
    llm_model: str = "claude-opus-5-5"
    llm_max_tokens: int = 16000
    # Server-side refusal fallback (Claude API only; off for Bedrock/Vertex/Foundry).
    llm_server_fallbacks: bool = True
    llm_timeout_seconds: float = 300.0

    # --- Retrieval (read-only use of the search service's Qdrant index) ---
    qdrant_url: str = "http://localhost:6333"
    qdrant_candidates_collection: str = "candidates"
    embedding_model: str = "BAAI/bge-small-en-v1.5"  # must match the search service
    retrieval_enabled: bool = True
    shortlist_pool_size: int = 50

    # --- Background task worker ---
    worker_enabled: bool = True
    worker_concurrency: int = 2
    worker_poll_seconds: float = 2.0
    # A task stuck in "running" longer than this is considered abandoned (e.g.
    # the process died) and is put back to "pending".
    task_lease_seconds: int = 900


@lru_cache
def get_settings() -> AssistantSettings:
    return AssistantSettings()


settings = get_settings()
