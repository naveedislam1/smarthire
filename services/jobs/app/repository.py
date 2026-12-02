"""Job data access."""

import json
import uuid

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import EmploymentType, JobStatus
from app.models import Job


class JobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, job: Job) -> Job:
        self.session.add(job)
        # flush, not commit: the service commits this together with its outbox event.
        await self.session.flush()
        await self.session.refresh(job)
        return job

    async def get(self, job_id: uuid.UUID) -> Job | None:
        return await self.session.get(Job, job_id)

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        statuses: tuple[JobStatus, ...] | None = None,
        recruiter_id: uuid.UUID | None = None,
        q: str | None = None,
        skill: str | None = None,
        location: str | None = None,
        employment_type: EmploymentType | None = None,
    ) -> tuple[list[Job], int]:
        conditions = []
        if statuses is not None:
            conditions.append(Job.status.in_(statuses))
        if recruiter_id is not None:
            conditions.append(Job.recruiter_id == recruiter_id)
        if q:
            like = f"%{q.strip()}%"
            conditions.append(or_(Job.title.ilike(like), Job.description.ilike(like)))
        if skill:
            # Skills are stored lower-case in a JSON list; match the quoted
            # element so "go" does not match "django" (portable: JSONB + SQLite).
            needle = json.dumps(skill.strip().lower())
            conditions.append(
                or_(
                    cast(Job.required_skills, String).ilike(f"%{needle}%"),
                    cast(Job.extracted_keywords, String).ilike(f"%{needle}%"),
                )
            )
        if location:
            conditions.append(Job.location.ilike(f"%{location.strip()}%"))
        if employment_type is not None:
            conditions.append(Job.employment_type == employment_type)

        stmt = select(Job).where(*conditions)
        count_stmt = select(func.count()).select_from(Job).where(*conditions)
        stmt = stmt.order_by(Job.created_at.desc()).limit(limit).offset(offset)
        items = list((await self.session.scalars(stmt)).all())
        total = (await self.session.scalar(count_stmt)) or 0
        return items, total

    async def update(self, job: Job) -> Job:
        # flush, not commit: the service commits this together with its outbox event.
        await self.session.flush()
        await self.session.refresh(job)
        return job

    async def delete(self, job: Job) -> None:
        await self.session.delete(job)
        # flush, not commit: the service commits this together with its outbox event.
        await self.session.flush()
