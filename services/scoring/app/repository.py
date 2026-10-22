"""Scoring data access."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApplicationScore


class ScoreRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, application_id: uuid.UUID) -> ApplicationScore | None:
        return await self.session.get(ApplicationScore, application_id)

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        candidate_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
    ) -> tuple[list[ApplicationScore], int]:
        stmt = select(ApplicationScore)
        count_stmt = select(func.count()).select_from(ApplicationScore)
        for column, value in (
            (ApplicationScore.candidate_id, candidate_id),
            (ApplicationScore.job_id, job_id),
        ):
            if value is not None:
                stmt = stmt.where(column == value)
                count_stmt = count_stmt.where(column == value)
        stmt = (
            stmt.order_by(ApplicationScore.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self.session.scalars(stmt)).all())
        total = (await self.session.scalar(count_stmt)) or 0
        return items, total
