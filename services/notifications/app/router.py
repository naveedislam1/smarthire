"""Notifications HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from smarthire_common.enums import Role
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity

from app.dependencies import get_notification_repository, security
from app.repository import NotificationRepository
from app.schemas import NotificationRead

router = APIRouter(
    prefix="/notifications",
    tags=["notifications"],
    dependencies=[Depends(security.get_current_identity)],
)

RepoDep = Annotated[NotificationRepository, Depends(get_notification_repository)]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]


@router.get("", response_model=Page[NotificationRead])
async def list_notifications(
    repo: RepoDep,
    identity: IdentityDep,
    pagination: Annotated[PaginationParams, Depends()],
    candidate_id: uuid.UUID | None = None,
) -> Page[NotificationRead]:
    # A candidate may only see their own notifications; recruiters may query any
    # candidate (or list all when no candidate_id is given).
    if identity.role == Role.CANDIDATE:
        candidate_id = identity.user_id

    items, total = await repo.list(
        limit=pagination.limit,
        offset=pagination.offset,
        candidate_id=candidate_id,
    )
    return Page[NotificationRead](
        items=[NotificationRead.model_validate(n) for n in items],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )
