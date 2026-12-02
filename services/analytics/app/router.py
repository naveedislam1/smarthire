"""Analytics HTTP routes — recruiter-facing Part A metrics."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from smarthire_common.enums import Role

from app import consumers
from app.dependencies import get_analytics_repository, security
from app.repository import AnalyticsRepository
from app.schemas import MetricsRead, TimelineEvent

router = APIRouter(prefix="/analytics", tags=["analytics"])

RepositoryDep = Annotated[AnalyticsRepository, Depends(get_analytics_repository)]


@router.get(
    "/metrics",
    response_model=MetricsRead,
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def get_metrics(repository: RepositoryDep) -> MetricsRead:
    data = await repository.metrics()
    return MetricsRead(**data)


@router.get(
    "/timeline/{entity_id}",
    response_model=list[TimelineEvent],
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def get_timeline(
    entity_id: str, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> list[TimelineEvent]:
    """Every event about a job, candidate or application, oldest first (from the
    raw event store in MongoDB)."""
    docs = await consumers.event_store.timeline(entity_id, limit=limit)
    return [TimelineEvent(**d) for d in docs]


@router.get(
    "/events/counts",
    response_model=dict[str, int],
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def event_counts() -> dict[str, int]:
    """How many events of each type have been seen (raw event store)."""
    return await consumers.event_store.counts_by_type()
