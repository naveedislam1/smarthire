"""Scoring data access."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApplicationScore, JobRef


class ScoreRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, application_id: uuid.UUID) -> ApplicationScore | None:
        return await self.session.get(ApplicationScore, application_id)

    async def job_owner(self, job_id: uuid.UUID) -> uuid.UUID | None:
        job = await self.session.get(JobRef, job_id)
        return job.recruiter_id if job is not None else None

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        candidate_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
        recruiter_id: uuid.UUID | None = None,
    ) -> tuple[list[ApplicationScore], int]:
        stmt = select(ApplicationScore)
        count_stmt = select(func.count()).select_from(ApplicationScore)
        if recruiter_id is not None:
            # This recruiter's jobs, or jobs whose owner is not known (yet).
            foreign = select(JobRef.id).where(
                JobRef.recruiter_id.is_not(None), JobRef.recruiter_id != recruiter_id
            )
            stmt = stmt.where(ApplicationScore.job_id.not_in(foreign))
            count_stmt = count_stmt.where(ApplicationScore.job_id.not_in(foreign))
        for column, value in (
            (ApplicationScore.candidate_id, candidate_id),
            (ApplicationScore.job_id, job_id),
        ):
            if value is not None:
                stmt = stmt.where(column == value)
                count_stmt = count_stmt.where(column == value)
        stmt = stmt.order_by(ApplicationScore.created_at.desc()).limit(limit).offset(offset)
        items = list((await self.session.scalars(stmt)).all())
        total = (await self.session.scalar(count_stmt)) or 0
        return items, total
