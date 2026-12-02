"""Candidates API schemas."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints


class CandidateBase(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=255)
    phone: str | None = Field(default=None, max_length=50)


class CandidateCreate(CandidateBase):
    pass


class CandidateUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    phone: str | None = Field(default=None, max_length=50)


class _ProfileFields(BaseModel):
    headline: str | None = Field(default=None, max_length=255)
    skills: list[str] = Field(default_factory=list)
    experience_years: int | None = Field(default=None, ge=0, le=80)
    resume_url: str | None = Field(default=None, max_length=1024)
    bio: str | None = None


class CandidateProfileUpsert(_ProfileFields):
    # Size limits apply to input only; the read model must serialise whatever is
    # stored (resume parsing can merge many skills into a profile).
    skills: list[Annotated[str, StringConstraints(max_length=64)]] = Field(
        default_factory=list, max_length=100
    )


class CandidateProfileRead(_ProfileFields):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class ResumeRead(BaseModel):
    """What was stored and parsed from an uploaded resume."""

    model_config = ConfigDict(from_attributes=True)

    candidate_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    extracted_skills: list[str]
    extracted_experience_years: int | None = None
    uploaded_at: datetime
    download_url: str
    text_preview: str


class CandidateRead(CandidateBase):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    profile: CandidateProfileRead | None = None
