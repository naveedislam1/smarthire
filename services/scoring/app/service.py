"""Scoring business logic (read side).

Scores are computed by the Kafka consumer (see ``app.consumers``); this service
layer serves the stored results with the same ownership rules used elsewhere:
a recruiter reads the scores for their own jobs, a candidate only their own.
"""

import uuid

from smarthire_common.enums import Role
from smarthire_common.exceptions import ForbiddenError, NotFoundError
from smarthire_common.pagination import Page
from smarthire_common.security import CurrentIdentity, ensure_owner

from app.repository import ScoreRepository
from app.schemas import ScoreRead


class ScoreService:
    def __init__(self, repository: ScoreRepository) -> None:
        self.repository = repository

    async def get_score(self, application_id: uuid.UUID, *, identity: CurrentIdentity) -> ScoreRead:
        score = await self.repository.get(application_id)
        if score is None:
            raise NotFoundError(f"No score for application {application_id}.")
        if identity.role == Role.RECRUITER:
            owner = await self.repository.job_owner(score.job_id)
            if owner is not None and owner != identity.user_id:
                raise ForbiddenError("This score is for another recruiter's job.")
        else:
            ensure_owner(identity, score.candidate_id)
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
        # Candidates only see their own scores; recruiters those for their jobs.
        recruiter_id = None
        if identity.role == Role.CANDIDATE:
            candidate_id = identity.user_id
        else:
            recruiter_id = identity.user_id
        items, total = await self.repository.list(
            limit=limit,
            offset=offset,
            candidate_id=candidate_id,
            job_id=job_id,
            recruiter_id=recruiter_id,
        )
        return Page[ScoreRead](
            items=[ScoreRead.model_validate(s) for s in items],
            total=total,
            limit=limit,
            offset=offset,
        )
