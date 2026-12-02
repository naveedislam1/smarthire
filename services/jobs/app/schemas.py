"""Jobs API schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from smarthire_common.enums import PIPELINE_STAGES, normalize_hiring_stages

from app.enums import EmploymentType, JobStatus


def _clean_skills(skills: list[str] | None) -> list[str] | None:
    if skills is None:
        return None
    return list(dict.fromkeys(s.strip().lower() for s in skills if s.strip()))


class JobBase(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    location: str | None = Field(default=None, max_length=255)
    employment_type: EmploymentType = EmploymentType.FULL_TIME
    required_skills: list[str] = Field(default_factory=list)
    hiring_stages: list[str] = Field(
        default_factory=lambda: list(PIPELINE_STAGES),
        description=f"Stages this job uses, from {list(PIPELINE_STAGES)}.",
    )
    min_experience_years: int | None = Field(default=None, ge=0, le=50)
    mandatory_skills: list[str] = Field(
        default_factory=list,
        description="Skills a candidate must list to be allowed to apply.",
    )


class JobCreate(JobBase):
    """recruiter_id is taken from the authenticated recruiter, not the payload."""

    _stages = field_validator("hiring_stages")(normalize_hiring_stages)
    _skills = field_validator("mandatory_skills")(_clean_skills)


class JobUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    location: str | None = Field(default=None, max_length=255)
    employment_type: EmploymentType | None = None
    required_skills: list[str] | None = None
    hiring_stages: list[str] | None = None
    min_experience_years: int | None = Field(default=None, ge=0, le=50)
    mandatory_skills: list[str] | None = None

    @field_validator("hiring_stages")
    @classmethod
    def _stages(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_hiring_stages(v)

    _skills = field_validator("mandatory_skills")(_clean_skills)


class JobRead(JobBase):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: JobStatus
    recruiter_id: uuid.UUID | None = None
    structured_content: dict | None = None
    extracted_keywords: list[str] = []
    created_at: datetime
    updated_at: datetime
