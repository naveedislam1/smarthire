"""AI assistant API schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


# --- capability inputs ---
class ShortlistIn(BaseModel):
    job_id: uuid.UUID
    top_k: int = Field(default=5, ge=1, le=20)


class ResumeSummaryIn(BaseModel):
    candidate_id: uuid.UUID


class JobDescriptionIn(BaseModel):
    job_id: uuid.UUID


class RankingExplanationIn(BaseModel):
    job_id: uuid.UUID
    candidate_id: uuid.UUID


class CandidateJobIn(BaseModel):
    job_id: uuid.UUID


class ExplainRequirementIn(BaseModel):
    job_id: uuid.UUID
    requirement: str = Field(min_length=1, max_length=500)


# --- outputs ---
class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class AssistantResponse(BaseModel):
    interaction_id: uuid.UUID
    kind: str
    answer: str
    data: dict[str, Any] = {}
    model: str | None = None
    stop_reason: str | None = None
    usage: Usage = Usage()
    latency_ms: int = 0


class TaskSubmit(BaseModel):
    kind: str
    input: dict[str, Any] = {}


class TaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    status: str
    input: dict[str, Any]
    result: dict[str, Any] | None = None
    error: str | None = None
    attempts: int = 0
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
