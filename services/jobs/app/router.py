"""Jobs HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from smarthire_common.enums import Role
from smarthire_common.exceptions import ServiceUnavailableError
from smarthire_common.logging import get_logger
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity

from app.dependencies import get_job_service, security
from app.enums import EmploymentType, JobStatus
from app.publishing.temporal_client import JobPublisher, get_temporal_publisher
from app.schemas import JobCreate, JobRead, JobUpdate
from app.service import JobService

router = APIRouter(
    prefix="/jobs",
    tags=["jobs"],
    dependencies=[Depends(security.get_current_identity)],
)

logger = get_logger(__name__)

ServiceDep = Annotated[JobService, Depends(get_job_service)]
RecruiterDep = Annotated[CurrentIdentity, Depends(security.require_role(Role.RECRUITER))]
PublisherDep = Annotated[JobPublisher, Depends(get_temporal_publisher)]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]


async def _start_workflow(service: JobService, publisher: JobPublisher, job_id: uuid.UUID) -> None:
    try:
        await publisher.start(str(job_id))
    except Exception as exc:
        logger.exception("Could not start publishing workflow for job %s", job_id)
        await service.mark_start_failed(job_id)
        raise ServiceUnavailableError(
            "The publishing workflow could not be started; the job was marked "
            "failed and can be published again."
        ) from exc


@router.post("", response_model=JobRead, status_code=status.HTTP_201_CREATED)
async def create_job(payload: JobCreate, service: ServiceDep, recruiter: RecruiterDep) -> JobRead:
    return await service.create_job(payload, recruiter_id=recruiter.user_id)


@router.get("", response_model=Page[JobRead])
async def list_jobs(
    service: ServiceDep,
    identity: IdentityDep,
    pagination: Annotated[PaginationParams, Depends()],
    status_filter: JobStatus | None = None,
    q: Annotated[str | None, Query(max_length=200, description="Text in title/description")] = None,
    skill: Annotated[str | None, Query(max_length=100)] = None,
    location: Annotated[str | None, Query(max_length=255)] = None,
    employment_type: EmploymentType | None = None,
    mine: Annotated[bool, Query(description="Recruiters: only my jobs")] = False,
) -> Page[JobRead]:
    """Browse and search jobs. Candidates only ever see published jobs."""
    is_candidate = identity.role == Role.CANDIDATE
    return await service.list_jobs(
        limit=pagination.limit,
        offset=pagination.offset,
        status=status_filter,
        candidate_view=is_candidate,
        recruiter_id=identity.user_id if (mine and not is_candidate) else None,
        q=q,
        skill=skill,
        location=location,
        employment_type=employment_type,
    )


@router.get("/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, service: ServiceDep, identity: IdentityDep) -> JobRead:
    return await service.get_job(job_id, candidate_view=identity.role == Role.CANDIDATE)


@router.patch("/{job_id}", response_model=JobRead)
async def update_job(
    job_id: uuid.UUID,
    payload: JobUpdate,
    service: ServiceDep,
    recruiter: RecruiterDep,
    publisher: PublisherDep,
) -> JobRead:
    # Editing a published job's content re-runs the publishing workflow.
    job, reprocess = await service.update_job(job_id, payload, owner_id=recruiter.user_id)
    if reprocess:
        await _start_workflow(service, publisher, job_id)
    return job


@router.put("/{job_id}/description-file", response_model=JobRead)
async def upload_description(
    job_id: uuid.UUID,
    service: ServiceDep,
    recruiter: RecruiterDep,
    publisher: PublisherDep,
    file: Annotated[UploadFile, File(description="Job description as PDF, DOCX or TXT")],
) -> JobRead:
    """Replace the job description with the text of an uploaded document."""
    data = await file.read()
    job, reprocess = await service.replace_description_from_file(
        job_id,
        filename=file.filename,
        content_type=file.content_type,
        data=data,
        owner_id=recruiter.user_id,
    )
    if reprocess:
        await _start_workflow(service, publisher, job_id)
    return job


@router.post("/{job_id}/publish", response_model=JobRead, status_code=status.HTTP_202_ACCEPTED)
async def publish_job(
    job_id: uuid.UUID,
    service: ServiceDep,
    recruiter: RecruiterDep,
    publisher: PublisherDep,
) -> JobRead:
    job = await service.request_publish(job_id, owner_id=recruiter.user_id)
    await _start_workflow(service, publisher, job_id)
    return job


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(job_id: uuid.UUID, service: ServiceDep, recruiter: RecruiterDep) -> None:
    await service.delete_job(job_id, owner_id=recruiter.user_id)
