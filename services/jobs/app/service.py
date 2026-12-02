"""Jobs business logic. Publishes job.* events for cross-service read-models."""

import uuid

from smarthire_common.documents import document_kind, extract_text, validate_size
from smarthire_common.events import (
    JOB_DELETED,
    TOPIC_JOB,
    EventEnvelope,
    KafkaEventPublisher,
    stage_and_commit,
)
from smarthire_common.exceptions import ForbiddenError, NotFoundError, ValidationError
from smarthire_common.pagination import Page

from app.enums import EmploymentType, JobStatus
from app.events import publish_job_upserted
from app.models import Job
from app.repository import JobRepository
from app.schemas import JobCreate, JobRead, JobUpdate

# A change to these re-derives skills/keywords/breakdown, so a live job reprocesses.
_CONTENT_FIELDS = {"title", "description", "required_skills"}
_LIVE_STATUSES = {JobStatus.PUBLISHED, JobStatus.READY}
# What candidates may see: published jobs only (never drafts or failed ones).
CANDIDATE_VISIBLE = (JobStatus.PUBLISHED, JobStatus.READY)


class JobService:
    def __init__(self, repository: JobRepository, publisher: KafkaEventPublisher) -> None:
        self.repository = repository
        self.publisher = publisher

    async def create_job(self, payload: JobCreate, *, recruiter_id: uuid.UUID) -> JobRead:
        job = Job(
            title=payload.title,
            description=payload.description,
            location=payload.location,
            employment_type=payload.employment_type,
            required_skills=payload.required_skills,
            hiring_stages=payload.hiring_stages,
            min_experience_years=payload.min_experience_years,
            mandatory_skills=payload.mandatory_skills,
            recruiter_id=recruiter_id,
            status=JobStatus.DRAFT,
        )
        job = await self.repository.create(job)
        await publish_job_upserted(self.repository.session, job)
        return JobRead.model_validate(job)

    async def get_job(self, job_id: uuid.UUID, *, candidate_view: bool = False) -> JobRead:
        job = await self._get_or_404(job_id)
        if candidate_view and job.status not in CANDIDATE_VISIBLE:
            raise NotFoundError(f"Job {job_id} not found.")  # don't reveal drafts
        return JobRead.model_validate(job)

    async def list_jobs(
        self,
        *,
        limit: int,
        offset: int,
        status: JobStatus | None = None,
        candidate_view: bool = False,
        recruiter_id: uuid.UUID | None = None,
        q: str | None = None,
        skill: str | None = None,
        location: str | None = None,
        employment_type: EmploymentType | None = None,
    ) -> Page[JobRead]:
        if candidate_view:
            statuses = (status,) if status in CANDIDATE_VISIBLE else CANDIDATE_VISIBLE
            if status is not None and status not in CANDIDATE_VISIBLE:
                statuses = ()
        else:
            statuses = (status,) if status is not None else None
        items, total = await self.repository.list(
            limit=limit,
            offset=offset,
            statuses=statuses,
            recruiter_id=recruiter_id,
            q=q,
            skill=skill,
            location=location,
            employment_type=employment_type,
        )
        return Page[JobRead](
            items=[JobRead.model_validate(j) for j in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def update_job(
        self, job_id: uuid.UUID, payload: JobUpdate, *, owner_id: uuid.UUID | None = None
    ) -> tuple[JobRead, bool]:
        """Apply the changes. Returns (job, reprocess): ``reprocess`` is True when
        a published job's content changed, so the caller must re-run the
        publishing workflow (skills/keywords/breakdown are derived from it)."""
        job = await self._get_owned(job_id, owner_id)
        changes = payload.model_dump(exclude_unset=True)
        content_changed = any(
            field in _CONTENT_FIELDS and getattr(job, field) != value
            for field, value in changes.items()
        )
        for field, value in changes.items():
            setattr(job, field, value)
        reprocess = content_changed and job.status in _LIVE_STATUSES
        if reprocess:
            job.status = JobStatus.PROCESSING
        job = await self.repository.update(job)
        await publish_job_upserted(self.repository.session, job)
        return JobRead.model_validate(job), reprocess

    async def replace_description_from_file(
        self,
        job_id: uuid.UUID,
        *,
        filename: str | None,
        content_type: str | None,
        data: bytes,
        owner_id: uuid.UUID | None = None,
    ) -> tuple[JobRead, bool]:
        """Set the description from an uploaded PDF/DOCX/TXT job description."""
        kind = document_kind(filename, content_type)
        validate_size(data)
        text = extract_text(data, kind)
        await self._get_owned(job_id, owner_id)  # check before parsing work counts
        return await self.update_job(job_id, JobUpdate(description=text), owner_id=owner_id)

    async def request_publish(
        self, job_id: uuid.UUID, *, owner_id: uuid.UUID | None = None
    ) -> JobRead:
        job = await self._get_owned(job_id, owner_id)
        if job.status not in {JobStatus.DRAFT, JobStatus.FAILED}:
            raise ValidationError(
                f"Only draft or failed jobs can be published (current status: {job.status})."
            )
        job.status = JobStatus.PROCESSING
        job = await self.repository.update(job)
        await publish_job_upserted(self.repository.session, job)
        return JobRead.model_validate(job)

    async def mark_start_failed(self, job_id: uuid.UUID) -> None:
        """The workflow could not be started: don't leave the job stuck in
        ``processing`` — mark it failed so it can be published again."""
        job = await self._get_or_404(job_id)
        job.status = JobStatus.FAILED
        await self.repository.update(job)
        await publish_job_upserted(self.repository.session, job)

    async def delete_job(self, job_id: uuid.UUID, *, owner_id: uuid.UUID | None = None) -> None:
        job = await self._get_owned(job_id, owner_id)
        await self.repository.delete(job)
        # One commit: the delete and its outbox event.
        await stage_and_commit(
            self.repository.session,
            TOPIC_JOB,
            EventEnvelope(type=JOB_DELETED, data={"id": str(job_id)}),
        )

    async def _get_owned(self, job_id: uuid.UUID, owner_id: uuid.UUID | None) -> Job:
        """The job, if ``owner_id`` (the acting recruiter) owns it."""
        job = await self._get_or_404(job_id)
        if owner_id is not None and job.recruiter_id is not None and job.recruiter_id != owner_id:
            raise ForbiddenError("Only the recruiter who owns this job can change it.")
        return job

    async def _get_or_404(self, job_id: uuid.UUID) -> Job:
        job = await self.repository.get(job_id)
        if job is None:
            raise NotFoundError(f"Job {job_id} not found.")
        return job
