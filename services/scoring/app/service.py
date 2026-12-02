"""Scoring business logic (read side).

Scores are computed by the Kafka consumer (see ``app.consumers``); this service
layer serves the stored results with the same ownership rules used elsewhere:
recruiters may read any score, a candidate only their own.
"""

import uuid

from smarthire_common.enums import Role
from smarthire_common.exceptions import NotFoundError
from smarthire_common.pagination import Page
from smarthire_common.security import CurrentIdentity, ensure_owner

from app.repository import ScoreRepository
from app.schemas import ScoreRead


class ScoreService:
    def __init__(self, repository: ScoreRepository) -> None:
        self.repository = repository

    async def get_score(
        self, application_id: uuid.UUID, *, identity: CurrentIdentity
    ) -> ScoreRead:
        score = await self.repository.get(application_id)
        if score is None:
            raise NotFoundError(f"No score for application {application_id}.")
        # Recruiters may read any score; a candidate only their own.
        ensure_owner(identity, score.candidate_id, allow_roles=(Role.RECRUITER,))
        return ScoreRead.model_validate(score)

    async def list_scores(
        self,
        *,
        limit: int,
        offset: int,
        candidate_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
        identity: CurrentIdentity,
    ) -> Page[ScoreRead]:
        # Candidates only ever see their own scores; recruiters see all.
        if identity.role == Role.CANDIDATE:
            candidate_id = identity.user_id
        items, total = await self.repository.list(
            limit=limit, offset=offset, candidate_id=candidate_id, job_id=job_id
        )
        return Page[ScoreRead](
            items=[ScoreRead.model_validate(s) for s in items],
            total=total,
            limit=limit,
            offset=offset,
        )
