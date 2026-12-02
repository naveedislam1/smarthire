"""AI assistant dependencies (JWT verify, provider, retriever, service)."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends
from smarthire_common.events import KafkaEventPublisher
from smarthire_common.security import build_security
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.database import get_session_factory
from app.llm import LLMProvider, get_provider
from app.retrieval import CandidateRetriever, get_retriever
from app.service import AssistantService

security = build_security(
    public_key=settings.public_key_pem(),
    algorithm=settings.jwt_algorithm,
    token_url=f"{settings.api_v1_prefix}/auth/login",
)

publisher = KafkaEventPublisher(settings.kafka_bootstrap_servers)

# Set by the app lifespan to the running worker's notify(), so a submitted task
# is picked up immediately instead of at the next poll.
_task_notifier: Callable[[], None] | None = None


def set_task_notifier(fn: Callable[[], None] | None) -> None:
    global _task_notifier
    _task_notifier = fn


def get_provider_dep() -> LLMProvider:
    return get_provider()


def get_retriever_dep() -> CandidateRetriever:
    return get_retriever()


def get_service(
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    provider: Annotated[LLMProvider, Depends(get_provider_dep)],
    retriever: Annotated[CandidateRetriever, Depends(get_retriever_dep)],
) -> AssistantService:
    return AssistantService(session_factory, provider, retriever, notify_task=_task_notifier)
