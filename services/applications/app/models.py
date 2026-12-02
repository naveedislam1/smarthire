"""Application model + local read-models of jobs and candidates.

``JobRef`` / ``CandidateRef`` are **read-models** kept up to date from Kafka
events (`job.*` / `candidate.*`). Apply-time eligibility is checked against these
local copies, so Jobs or Candidates being down does not block applying.
"""

import uuid
from datetime import UTC, datetime

from smarthire_common.enums import PIPELINE_STAGES
from smarthire_common.models import TimestampMixin, UUIDMixin
from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.enums import ApplicationStatus, InterviewStatus

JSONList = JSON().with_variant(JSONB(), "postgresql")


class Application(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("job_id", "candidate_id", name="uq_application_job_candidate"),
    )

    # Plain UUIDs — jobs/candidates live in other services (no cross-service FK).
    job_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    status: Mapped[ApplicationStatus] = mapped_column(
        SAEnum(ApplicationStatus, name="application_status"),
        default=ApplicationStatus.APPLIED,
        nullable=False,
        index=True,
    )
    stage_history: Mapped[list[dict]] = mapped_column(JSONList, default=list, nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApplicationNote(UUIDMixin, Base):
    """A recruiter's note on an application (durable, listed newest first)."""

    __tablename__ = "application_notes"

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), index=True, nullable=False
    )
    author_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    body: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),  # microsecond precision for ordering
        server_default=func.now(),
        nullable=False,
    )


class Interview(UUIDMixin, TimestampMixin, Base):
    """One interview round for an application in the ``interview`` stage."""

    __tablename__ = "interviews"

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), index=True, nullable=False
    )
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interviewer: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[InterviewStatus] = mapped_column(
        SAEnum(InterviewStatus, name="interview_status"),
        default=InterviewStatus.SCHEDULED,
        nullable=False,
    )
    feedback: Mapped[str | None] = mapped_column(String, nullable=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)


class JobRef(Base):
    """Read-model: the job state needed to apply and to move an application
    through the job's own pipeline (fed by job.* events)."""

    __tablename__ = "job_refs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The owning recruiter; None for jobs from events that predate the field.
    recruiter_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    hiring_stages: Mapped[list[str]] = mapped_column(
        JSONList, default=lambda: list(PIPELINE_STAGES), nullable=False
    )
    min_experience_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mandatory_skills: Mapped[list[str]] = mapped_column(JSONList, default=list, nullable=False)


class CandidateRef(Base):
    """Read-model: the candidate facts eligibility needs (fed by candidate.*)."""

    __tablename__ = "candidate_refs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    skills: Mapped[list[str]] = mapped_column(JSONList, default=list, nullable=False)
    experience_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
