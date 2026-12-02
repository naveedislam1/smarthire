"""Applications API schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.enums import ApplicationStatus, InterviewStatus


class ApplicationCreate(BaseModel):
    job_id: uuid.UUID
    candidate_id: uuid.UUID


class StageUpdate(BaseModel):
    status: ApplicationStatus
    note: str | None = Field(
        default=None,
        max_length=2000,
        description="Why the application moved (kept in its stage history). "
        "Use it to record the reason for a hire/reject decision.",
    )


class ApplicationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    candidate_id: uuid.UUID
    status: ApplicationStatus
    stage_history: list[dict]
    applied_at: datetime
    created_at: datetime
    updated_at: datetime


class NoteCreate(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class NoteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    author_id: uuid.UUID
    body: str
    created_at: datetime


class InterviewCreate(BaseModel):
    scheduled_at: datetime
    interviewer: str | None = Field(default=None, max_length=255)
    location: str | None = Field(default=None, max_length=255, description="Room or link")


class InterviewUpdate(BaseModel):
    scheduled_at: datetime | None = None
    interviewer: str | None = Field(default=None, max_length=255)
    location: str | None = Field(default=None, max_length=255)
    status: InterviewStatus | None = None
    feedback: str | None = Field(default=None, max_length=5000)
    rating: int | None = Field(default=None, ge=1, le=5)


class InterviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    round: int
    scheduled_at: datetime
    interviewer: str | None
    location: str | None
    status: InterviewStatus
    feedback: str | None
    rating: int | None
    created_at: datetime
    updated_at: datetime
