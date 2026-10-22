"""Scoring HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity

from app.dependencies import get_score_service, security
from app.schemas import ScoreRead
from app.service import ScoreService

router = APIRouter(
    prefix="/scores",
    tags=["scores"],
    dependencies=[Depends(security.get_current_identity)],
)

ServiceDep = Annotated[ScoreService, Depends(get_score_service)]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]


@router.get("", response_model=Page[ScoreRead])
async def list_scores(
    service: ServiceDep,
    identity: IdentityDep,
    pagination: Annotated[PaginationParams, Depends()],
    candidate_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
) -> Page[ScoreRead]:
    return await service.list_scores(
        limit=pagination.limit,
        offset=pagination.offset,
        candidate_id=candidate_id,
        job_id=job_id,
        identity=identity,
    )


@router.get("/{application_id}", response_model=ScoreRead)
async def get_score(
    application_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> ScoreRead:
    return await service.get_score(application_id, identity=identity)
