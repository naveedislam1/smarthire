"""Analytics HTTP routes — recruiter-facing Part A metrics."""

from typing import Annotated

from fastapi import APIRouter, Depends
from smarthire_common.enums import Role

from app.dependencies import get_analytics_repository, security
from app.repository import AnalyticsRepository
from app.schemas import MetricsRead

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
