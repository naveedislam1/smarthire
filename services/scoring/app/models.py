"""Scoring models: local read-models of candidates/jobs + computed scores.

``CandidateRef`` / ``JobRef`` are **read-models** kept current from Kafka events
(`candidate.*` / `job.*`). ``ApplicationScore`` holds the skills-match score
computed when a candidate applies (`application.created`).
"""

import uuid

from smarthire_common.models import TimestampMixin
from sqlalchemy import JSON, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

JSONList = JSON().with_variant(JSONB(), "postgresql")


class CandidateRef(Base):
    """Read-model: candidate skills (fed by candidate.* events)."""

    __tablename__ = "candidate_refs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    skills: Mapped[list[str]] = mapped_column(JSONList, default=list, nullable=False)


class JobRef(Base):
    """Read-model: job required skills (fed by job.* events)."""

    __tablename__ = "job_refs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    # The owning recruiter (scopes who may read the job's scores).
    recruiter_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    required_skills: Mapped[list[str]] = mapped_column(JSONList, default=list, nullable=False)


class ApplicationScore(TimestampMixin, Base):
    """The skills-match score computed for an application."""

    __tablename__ = "application_scores"

    application_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    matched_skills: Mapped[list[str]] = mapped_column(JSONList, default=list, nullable=False)
