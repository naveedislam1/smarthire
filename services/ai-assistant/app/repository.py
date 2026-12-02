"""Read access to the assistant's read-models (used by the graphs' retrieve nodes)."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CandidateDoc, JobDoc, ScoreDoc

FALLBACK_POOL_LIMIT = 500


class ReadModels:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def job(self, job_id: uuid.UUID) -> JobDoc | None:
        return await self.session.get(JobDoc, job_id)

    async def candidate(self, candidate_id: uuid.UUID) -> CandidateDoc | None:
        return await self.session.get(CandidateDoc, candidate_id)

    async def candidates(self, ids: list[uuid.UUID]) -> list[CandidateDoc]:
        if not ids:
            return []
        rows = await self.session.scalars(select(CandidateDoc).where(CandidateDoc.id.in_(ids)))
        return list(rows.all())

    async def any_candidates(self, limit: int = FALLBACK_POOL_LIMIT) -> list[CandidateDoc]:
        rows = await self.session.scalars(
            select(CandidateDoc).order_by(CandidateDoc.updated_at.desc()).limit(limit)
        )
        return list(rows.all())

    async def applicant_ids(self, job_id: uuid.UUID) -> list[uuid.UUID]:
        rows = await self.session.scalars(
            select(ScoreDoc.candidate_id).where(ScoreDoc.job_id == job_id)
        )
        return list(dict.fromkeys(rows.all()))

    async def score(self, job_id: uuid.UUID, candidate_id: uuid.UUID) -> ScoreDoc | None:
        rows = await self.session.scalars(
            select(ScoreDoc)
            .where(ScoreDoc.job_id == job_id, ScoreDoc.candidate_id == candidate_id)
            .limit(1)
        )
        return rows.first()
