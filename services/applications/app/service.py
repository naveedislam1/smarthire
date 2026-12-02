"""Applications business logic.

Eligibility is checked against **local read-models** (JobRef/CandidateRef) fed by
Kafka events — so applying does not depend on the Jobs/Candidates services being
up. Publishes application.* events.
"""

from __future__ import annotations  # the `list` method shadows the builtin

import uuid
from datetime import UTC, datetime

from smarthire_common.config import BaseServiceSettings
from smarthire_common.enums import Role
from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_INTERVIEW_SCHEDULED,
    APPLICATION_INTERVIEW_UPDATED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    TOPIC_APPLICATION,
    EventEnvelope,
    KafkaEventPublisher,
    stage_and_commit,
)
from smarthire_common.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from smarthire_common.pagination import Page
from smarthire_common.security import CurrentIdentity, ensure_owner

from app.enums import (
    TERMINAL_STATUSES,
    ApplicationStatus,
    InterviewStatus,
    allowed_transitions,
)
from app.models import Application, ApplicationNote, CandidateRef, Interview, JobRef
from app.repository import ApplicationRepository
from app.schemas import (
    ApplicationRead,
    InterviewCreate,
    InterviewRead,
    InterviewUpdate,
    NoteRead,
)

# Job statuses that are open for applications (mirrors the jobs service).
_APPLYABLE = {"published", "ready"}


class ApplicationService:
    def __init__(
        self,
        repository: ApplicationRepository,
        publisher: KafkaEventPublisher,
        settings: BaseServiceSettings,
    ) -> None:
        self.repository = repository
        self.publisher = publisher
        self.max_active = getattr(settings, "max_active_applications", 10)

    async def apply(
        self,
        job_id: uuid.UUID,
        candidate_id: uuid.UUID,
        *,
        idempotent: bool = False,
        identity: CurrentIdentity,
    ) -> ApplicationRead:
        # Ownership: a candidate may only apply as themselves (candidate_id is
        # the applicant's user id). The route already restricts this to the
        # candidate role, so there is no recruiter bypass here.
        ensure_owner(identity, candidate_id)
        # Eligibility checked against local read-models (resilient to Jobs/
        # Candidates downtime).
        candidate_ref = await self.repository.get_candidate_ref(candidate_id)
        if candidate_ref is None:
            raise ValidationError(f"Unknown candidate {candidate_id}.")
        job_ref = await self.repository.get_job_ref(job_id)
        if job_ref is None:
            raise ValidationError(f"Unknown job {job_id}.")
        if job_ref.status not in _APPLYABLE:
            raise ValidationError(f"Job is not open for applications (status: {job_ref.status}).")

        existing = await self.repository.get_for_pair(job_id, candidate_id)
        if existing is not None:
            if idempotent:
                return ApplicationRead.model_validate(existing)
            raise ConflictError("This candidate has already applied to this job.")

        _check_job_rules(job_ref, candidate_ref)

        if await self.repository.count_active_for_candidate(candidate_id) >= self.max_active:
            raise ValidationError(
                f"Candidate has reached the active application limit ({self.max_active})."
            )

        application = Application(
            job_id=job_id,
            candidate_id=candidate_id,
            status=ApplicationStatus.APPLIED,
            stage_history=[_entry(ApplicationStatus.APPLIED, by=identity.user_id)],
        )
        application = await self.repository.create(application)
        await self._publish(APPLICATION_CREATED, application, job_ref=job_ref)
        return ApplicationRead.model_validate(application)

    async def get(self, application_id: uuid.UUID, *, identity: CurrentIdentity) -> ApplicationRead:
        application = await self._get_accessible(application_id, identity)
        return ApplicationRead.model_validate(application)

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        job_id: uuid.UUID | None = None,
        candidate_id: uuid.UUID | None = None,
        status: ApplicationStatus | None = None,
        identity: CurrentIdentity,
    ) -> Page[ApplicationRead]:
        # Candidates only see their own applications; recruiters only those to
        # their own jobs.
        recruiter_id = None
        if identity.role == Role.CANDIDATE:
            candidate_id = identity.user_id
        else:
            recruiter_id = identity.user_id
        items, total = await self.repository.list(
            limit=limit,
            offset=offset,
            job_id=job_id,
            candidate_id=candidate_id,
            status=status,
            recruiter_id=recruiter_id,
        )
        return Page[ApplicationRead](
            items=[ApplicationRead.model_validate(a) for a in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def advance_stage(
        self,
        application_id: uuid.UUID,
        new_status: ApplicationStatus,
        *,
        note: str | None = None,
        identity: CurrentIdentity,
    ) -> ApplicationRead:
        """Move an application one step through its job's pipeline, or decide it
        (hired / rejected). ``note`` records why, in the stage history."""
        application = await self._get_accessible(application_id, identity)
        job_ref = await self.repository.get_job_ref(application.job_id)
        stages = job_ref.hiring_stages if job_ref is not None else None
        allowed = allowed_transitions(application.status, stages)
        if new_status not in allowed:
            options = ", ".join(sorted(allowed)) or "none (the application is closed)"
            raise ValidationError(
                f"Cannot move application from {application.status} to {new_status}; "
                f"allowed next: {options}."
            )
        application.status = new_status
        application.stage_history = [
            *application.stage_history,
            _entry(new_status, by=identity.user_id, note=note),
        ]
        application = await self.repository.save(application)
        await self._publish(APPLICATION_STAGE_CHANGED, application, job_ref=job_ref)
        return ApplicationRead.model_validate(application)

    # --- Recruiter notes ---
    async def add_note(
        self, application_id: uuid.UUID, body: str, *, identity: CurrentIdentity
    ) -> NoteRead:
        await self._get_accessible(application_id, identity)
        note = ApplicationNote(application_id=application_id, author_id=identity.user_id, body=body)
        await self.repository.add(note)
        await self.repository.session.commit()
        return NoteRead.model_validate(note)

    async def list_notes(
        self, application_id: uuid.UUID, *, identity: CurrentIdentity
    ) -> list[NoteRead]:
        await self._get_accessible(application_id, identity)
        notes = await self.repository.list_notes(application_id)
        return [NoteRead.model_validate(n) for n in notes]

    # --- Interviews ---
    async def schedule_interview(
        self, application_id: uuid.UUID, payload: InterviewCreate, *, identity: CurrentIdentity
    ) -> InterviewRead:
        application = await self._get_accessible(application_id, identity)
        if application.status != ApplicationStatus.INTERVIEW:
            raise ValidationError(
                "Interviews can only be scheduled while the application is in the "
                f"interview stage (it is {application.status})."
            )
        existing = await self.repository.list_interviews(application_id)
        interview = Interview(
            application_id=application_id,
            round=len(existing) + 1,
            scheduled_at=payload.scheduled_at,
            interviewer=payload.interviewer,
            location=payload.location,
            status=InterviewStatus.SCHEDULED,
        )
        await self.repository.add(interview)
        await self._publish_interview(APPLICATION_INTERVIEW_SCHEDULED, application, interview)
        return InterviewRead.model_validate(interview)

    async def update_interview(
        self,
        application_id: uuid.UUID,
        interview_id: uuid.UUID,
        payload: InterviewUpdate,
        *,
        identity: CurrentIdentity,
    ) -> InterviewRead:
        application = await self._get_accessible(application_id, identity)
        interview = await self.repository.get_interview(application_id, interview_id)
        if interview is None:
            raise NotFoundError(f"Interview {interview_id} not found.")
        changes = payload.model_dump(exclude_unset=True)
        if interview.status != InterviewStatus.SCHEDULED and (
            "scheduled_at" in changes or changes.get("status") == InterviewStatus.SCHEDULED
        ):
            raise ValidationError(f"The interview is already {interview.status}.")
        candidate_visible = ("status" in changes and changes["status"] != interview.status) or (
            "scheduled_at" in changes and changes["scheduled_at"] != interview.scheduled_at
        )
        for field, value in changes.items():
            setattr(interview, field, value)
        await self.repository.session.flush()
        await self.repository.session.refresh(interview)
        if candidate_visible:
            await self._publish_interview(APPLICATION_INTERVIEW_UPDATED, application, interview)
        else:  # feedback / rating only: internal, no event
            await self.repository.session.commit()
        return InterviewRead.model_validate(interview)

    async def list_interviews(
        self, application_id: uuid.UUID, *, identity: CurrentIdentity
    ) -> list[InterviewRead]:
        await self._get_accessible(application_id, identity)
        items = [
            InterviewRead.model_validate(i)
            for i in await self.repository.list_interviews(application_id)
        ]
        if identity.role == Role.CANDIDATE:  # feedback and ratings are internal
            items = [i.model_copy(update={"feedback": None, "rating": None}) for i in items]
        return items

    async def withdraw(
        self, application_id: uuid.UUID, *, identity: CurrentIdentity
    ) -> ApplicationRead:
        application = await self._get_or_404(application_id)
        # Owner-only: a candidate withdraws their own application.
        ensure_owner(identity, application.candidate_id)
        if application.status in TERMINAL_STATUSES:
            raise ValidationError(f"Cannot withdraw an application in state {application.status}.")
        application.status = ApplicationStatus.WITHDRAWN
        application.stage_history = [
            *application.stage_history,
            _entry(ApplicationStatus.WITHDRAWN, by=identity.user_id),
        ]
        application = await self.repository.save(application)
        await self._publish(APPLICATION_WITHDRAWN, application)
        return ApplicationRead.model_validate(application)

    async def _get_accessible(
        self, application_id: uuid.UUID, identity: CurrentIdentity
    ) -> Application:
        """The application, if ``identity`` may see it: the candidate who applied,
        or the recruiter who owns the job."""
        application = await self._get_or_404(application_id)
        if identity.role == Role.RECRUITER:
            job_ref = await self.repository.get_job_ref(application.job_id)
            owner = job_ref.recruiter_id if job_ref is not None else None
            if owner is not None and owner != identity.user_id:
                raise ForbiddenError("This application is for another recruiter's job.")
        else:
            ensure_owner(identity, application.candidate_id)
        return application

    async def _get_or_404(self, application_id: uuid.UUID) -> Application:
        application = await self.repository.get(application_id)
        if application is None:
            raise NotFoundError(f"Application {application_id} not found.")
        return application

    async def _publish(
        self,
        event_type: str,
        application: Application,
        *,
        job_ref: JobRef | None = None,
        extra: dict | None = None,
    ) -> None:
        # Stage the event in the transactional outbox: one commit persists the
        # application change (only flushed by the repository) and the event.
        if job_ref is None:
            job_ref = await self.repository.get_job_ref(application.job_id)
        await stage_and_commit(
            self.repository.session,
            TOPIC_APPLICATION,
            EventEnvelope(
                type=event_type,
                data={
                    "id": str(application.id),
                    "job_id": str(application.job_id),
                    "job_title": job_ref.title if job_ref else None,
                    "candidate_id": str(application.candidate_id),
                    "status": application.status.value,
                    **(extra or {}),
                },
            ),
        )

    async def _publish_interview(
        self, event_type: str, application: Application, interview: Interview
    ) -> None:
        await self._publish(
            event_type,
            application,
            extra={
                "application_id": str(application.id),
                "interview_id": str(interview.id),
                "round": interview.round,
                "scheduled_at": interview.scheduled_at.isoformat(),
                "interview_status": interview.status.value,
            },
        )


def _check_job_rules(job: JobRef, candidate: CandidateRef) -> None:
    """Job-specific eligibility: mandatory skills and minimum experience."""
    have = {s.lower() for s in (candidate.skills or [])}
    missing = [s for s in (job.mandatory_skills or []) if s.lower() not in have]
    if missing:
        raise ValidationError(
            f"Not eligible: this job requires {', '.join(missing)} on your profile."
        )
    if job.min_experience_years and (candidate.experience_years or 0) < job.min_experience_years:
        raise ValidationError(
            f"Not eligible: this job requires at least {job.min_experience_years} "
            "years of experience."
        )


def _entry(
    status: ApplicationStatus, *, by: uuid.UUID | None = None, note: str | None = None
) -> dict:
    entry: dict = {"status": status.value, "at": datetime.now(UTC).isoformat()}
    if by is not None:
        entry["by"] = str(by)
    if note:
        entry["note"] = note
    return entry
