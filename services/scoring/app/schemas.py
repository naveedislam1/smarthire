"""Scoring API schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ScoreRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    application_id: uuid.UUID
    job_id: uuid.UUID
    candidate_id: uuid.UUID
    score: float
    matched_skills: list[str]
    created_at: datetime
