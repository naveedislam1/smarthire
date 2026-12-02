"""Applications data access + read-model upserts."""

from __future__ import annotations  # the `list` method shadows the builtin

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import ACTIVE_APPLICATION_STATUSES, ApplicationStatus
from app.models import Application, ApplicationNote, CandidateRef, Interview, JobRef


class ApplicationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, application: Application) -> Application:
        self.session.add(application)
        # flush, not commit: the service commits this together with its outbox event.
        await self.session.flush()
        await self.session.refresh(application)
        return application

    async def get(self, application_id: uuid.UUID) -> Application | None:
        return await self.session.get(Application, application_id)

    async def get_for_pair(self, job_id: uuid.UUID, candidate_id: uuid.UUID) -> Application | None:
        return await self.session.scalar(
            select(Application).where(
                Application.job_id == job_id,
                Application.candidate_id == candidate_id,
            )
        )

    async def count_active_for_candidate(self, candidate_id: uuid.UUID) -> int:
        stmt = (
            select(func.count())
            .select_from(Application)
            .where(
                Application.candidate_id == candidate_id,
                Application.status.in_(tuple(ACTIVE_APPLICATION_STATUSES)),
            )
        )
        return (await self.session.scalar(stmt)) or 0

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        job_id: uuid.UUID | None = None,
        candidate_id: uuid.UUID | None = None,
        status: ApplicationStatus | None = None,
        recruiter_id: uuid.UUID | None = None,
    ) -> tuple[list[Application], int]:
        stmt = select(Application)
        count_stmt = select(func.count()).select_from(Application)
        if recruiter_id is not None:
            # Only applications to this recruiter's jobs (or jobs whose owner is
            # not known yet — events from before ownership was tracked).
            owned = select(JobRef.id).where(
                or_(JobRef.recruiter_id == recruiter_id, JobRef.recruiter_id.is_(None))
            )
            stmt = stmt.where(Application.job_id.in_(owned))
            count_stmt = count_stmt.where(Application.job_id.in_(owned))
        for column, value in (
            (Application.job_id, job_id),
            (Application.candidate_id, candidate_id),
            (Application.status, status),
        ):
            if value is not None:
                stmt = stmt.where(column == value)
                count_stmt = count_stmt.where(column == value)
        stmt = stmt.order_by(Application.applied_at.desc()).limit(limit).offset(offset)
        items = list((await self.session.scalars(stmt)).all())
        total = (await self.session.scalar(count_stmt)) or 0
        return items, total

    async def save(self, application: Application) -> Application:
        # flush, not commit: the service commits this together with its outbox event.
        await self.session.flush()
        await self.session.refresh(application)
        return application

    # --- Read-model helpers ---
    async def get_job_ref(self, job_id: uuid.UUID) -> JobRef | None:
        return await self.session.get(JobRef, job_id)

    async def get_candidate_ref(self, candidate_id: uuid.UUID) -> CandidateRef | None:
        return await self.session.get(CandidateRef, candidate_id)

    # --- Notes & interviews ---
    async def add(self, obj) -> None:
        self.session.add(obj)
        # flush, not commit: the service decides when to commit.
        await self.session.flush()
        await self.session.refresh(obj)

    async def list_notes(self, application_id: uuid.UUID) -> list[ApplicationNote]:
        stmt = (
            select(ApplicationNote)
            .where(ApplicationNote.application_id == application_id)
            .order_by(ApplicationNote.created_at.desc())
        )
        return list((await self.session.scalars(stmt)).all())

    async def list_interviews(self, application_id: uuid.UUID) -> list[Interview]:
        stmt = (
            select(Interview)
            .where(Interview.application_id == application_id)
            .order_by(Interview.round)
        )
        return list((await self.session.scalars(stmt)).all())

    async def get_interview(
        self, application_id: uuid.UUID, interview_id: uuid.UUID
    ) -> Interview | None:
        interview = await self.session.get(Interview, interview_id)
        if interview is None or interview.application_id != application_id:
            return None
        return interview
