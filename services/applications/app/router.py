"""Applications HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, status
from smarthire_common.enums import Role
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity

from app.dependencies import get_application_service, security
from app.enums import ApplicationStatus
from app.schemas import (
    ApplicationCreate,
    ApplicationRead,
    InterviewCreate,
    InterviewRead,
    InterviewUpdate,
    NoteCreate,
    NoteRead,
    StageUpdate,
)
from app.service import ApplicationService

router = APIRouter(
    prefix="/applications",
    tags=["applications"],
    dependencies=[Depends(security.get_current_identity)],
)

ServiceDep = Annotated[ApplicationService, Depends(get_application_service)]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]


@router.post(
    "",
    response_model=ApplicationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(security.require_role(Role.CANDIDATE))],
)
async def apply(
    payload: ApplicationCreate,
    service: ServiceDep,
    identity: IdentityDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ApplicationRead:
    return await service.apply(
        payload.job_id,
        payload.candidate_id,
        idempotent=idempotency_key is not None,
        identity=identity,
    )


@router.get("", response_model=Page[ApplicationRead])
async def list_applications(
    service: ServiceDep,
    identity: IdentityDep,
    pagination: Annotated[PaginationParams, Depends()],
    job_id: uuid.UUID | None = None,
    candidate_id: uuid.UUID | None = None,
    status_filter: ApplicationStatus | None = None,
) -> Page[ApplicationRead]:
    return await service.list(
        limit=pagination.limit,
        offset=pagination.offset,
        job_id=job_id,
        candidate_id=candidate_id,
        status=status_filter,
        identity=identity,
    )


@router.get("/{application_id}", response_model=ApplicationRead)
async def get_application(
    application_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> ApplicationRead:
    return await service.get(application_id, identity=identity)


@router.patch(
    "/{application_id}/stage",
    response_model=ApplicationRead,
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def advance_stage(
    application_id: uuid.UUID, payload: StageUpdate, service: ServiceDep, identity: IdentityDep
) -> ApplicationRead:
    """Move to the next stage of the job's pipeline, or decide (hired/rejected).
    ``note`` records the reason in the stage history."""
    return await service.advance_stage(
        application_id, payload.status, note=payload.note, identity=identity
    )


@router.post(
    "/{application_id}/withdraw",
    response_model=ApplicationRead,
    dependencies=[Depends(security.require_role(Role.CANDIDATE))],
)
async def withdraw(
    application_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> ApplicationRead:
    return await service.withdraw(application_id, identity=identity)


RecruiterOnly = [Depends(security.require_role(Role.RECRUITER))]


@router.post(
    "/{application_id}/notes",
    response_model=NoteRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=RecruiterOnly,
)
async def add_note(
    application_id: uuid.UUID, payload: NoteCreate, service: ServiceDep, identity: IdentityDep
) -> NoteRead:
    return await service.add_note(application_id, payload.body, identity=identity)


@router.get("/{application_id}/notes", response_model=list[NoteRead], dependencies=RecruiterOnly)
async def list_notes(
    application_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> list[NoteRead]:
    return await service.list_notes(application_id, identity=identity)


@router.post(
    "/{application_id}/interviews",
    response_model=InterviewRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=RecruiterOnly,
)
async def schedule_interview(
    application_id: uuid.UUID, payload: InterviewCreate, service: ServiceDep, identity: IdentityDep
) -> InterviewRead:
    return await service.schedule_interview(application_id, payload, identity=identity)


@router.get("/{application_id}/interviews", response_model=list[InterviewRead])
async def list_interviews(
    application_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> list[InterviewRead]:
    """Recruiters see everything; the candidate sees their schedule (no feedback)."""
    return await service.list_interviews(application_id, identity=identity)


@router.patch(
    "/{application_id}/interviews/{interview_id}",
    response_model=InterviewRead,
    dependencies=RecruiterOnly,
)
async def update_interview(
    application_id: uuid.UUID,
    interview_id: uuid.UUID,
    payload: InterviewUpdate,
    service: ServiceDep,
    identity: IdentityDep,
) -> InterviewRead:
    """Reschedule, record the outcome (completed / cancelled / no_show), or add
    feedback and a 1–5 rating."""
    return await service.update_interview(application_id, interview_id, payload, identity=identity)
