"""Candidates HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Response, UploadFile, status
from smarthire_common.enums import Role
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity, ensure_owner

from app.dependencies import get_candidate_service, security
from app.schemas import (
    CandidateCreate,
    CandidateProfileRead,
    CandidateProfileUpsert,
    CandidateRead,
    CandidateUpdate,
    ResumeRead,
)
from app.service import CandidateService

router = APIRouter(
    prefix="/candidates",
    tags=["candidates"],
    dependencies=[Depends(security.get_current_identity)],
)

ServiceDep = Annotated[CandidateService, Depends(get_candidate_service)]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]

# Recruiters may read any candidate (the pool); writes are owner-only.
_READ_ROLES = (Role.RECRUITER,)


@router.post(
    "",
    response_model=CandidateRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(security.require_role(Role.CANDIDATE))],
)
async def register_candidate(
    payload: CandidateCreate, service: ServiceDep, identity: IdentityDep
) -> CandidateRead:
    # A candidate self-registers; the record is keyed by their user id.
    return await service.register_candidate(payload, user_id=identity.user_id)


@router.get(
    "",
    response_model=Page[CandidateRead],
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def list_candidates(
    service: ServiceDep, pagination: Annotated[PaginationParams, Depends()]
) -> Page[CandidateRead]:
    return await service.list_candidates(
        limit=pagination.limit, offset=pagination.offset
    )


@router.get("/{candidate_id}", response_model=CandidateRead)
async def get_candidate(
    candidate_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> CandidateRead:
    ensure_owner(identity, candidate_id, allow_roles=_READ_ROLES)
    return await service.get_candidate(candidate_id)


@router.patch("/{candidate_id}", response_model=CandidateRead)
async def update_candidate(
    candidate_id: uuid.UUID,
    payload: CandidateUpdate,
    service: ServiceDep,
    identity: IdentityDep,
) -> CandidateRead:
    ensure_owner(identity, candidate_id)  # owner-only (no recruiter write)
    return await service.update_candidate(candidate_id, payload)


@router.delete("/{candidate_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_candidate(
    candidate_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> None:
    ensure_owner(identity, candidate_id)
    await service.delete_candidate(candidate_id)


@router.put("/{candidate_id}/profile", response_model=CandidateProfileRead)
async def upsert_profile(
    candidate_id: uuid.UUID,
    payload: CandidateProfileUpsert,
    service: ServiceDep,
    identity: IdentityDep,
) -> CandidateProfileRead:
    ensure_owner(identity, candidate_id)
    return await service.upsert_profile(candidate_id, payload)


@router.get("/{candidate_id}/profile", response_model=CandidateProfileRead)
async def get_profile(
    candidate_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> CandidateProfileRead:
    ensure_owner(identity, candidate_id, allow_roles=_READ_ROLES)
    return await service.get_profile(candidate_id)


@router.put("/{candidate_id}/resume", response_model=ResumeRead)
async def upload_resume(
    candidate_id: uuid.UUID,
    service: ServiceDep,
    identity: IdentityDep,
    file: Annotated[UploadFile, File(description="Resume as PDF, DOCX or TXT (max 5 MB)")],
) -> ResumeRead:
    """Upload (or replace) the resume. Its text is parsed for skills and years of
    experience, which are merged into the profile."""
    ensure_owner(identity, candidate_id)
    data = await file.read()
    return await service.upload_resume(
        candidate_id, filename=file.filename, content_type=file.content_type, data=data
    )


@router.get(
    "/{candidate_id}/resume",
    response_class=Response,
    responses={200: {"description": "The resume file"}},
)
async def download_resume(
    candidate_id: uuid.UUID, service: ServiceDep, identity: IdentityDep
) -> Response:
    ensure_owner(identity, candidate_id, allow_roles=_READ_ROLES)
    resume = await service.get_resume(candidate_id)
    safe_name = resume.filename.replace('"', "")
    return Response(
        content=resume.data,
        media_type=resume.content_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )
