"""AI assistant models.

* ``JobDoc`` / ``CandidateDoc`` / ``ScoreDoc`` are **read-models** kept current
  from Kafka (``job.*``, ``candidate.*``, ``application.scored``) so the
  assistant never calls back into the owning services on the request path.
* ``AssistantTask`` is a durable, non-blocking unit of AI work executed by the
  in-service worker (``?mode=async``).
* ``AssistantInteraction`` is one completed assistant run (sync, streamed or
  async) — the record the ``assistant.query`` usage event is committed with.
"""

import uuid
from datetime import datetime

from smarthire_common.models import TimestampMixin
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")


class JobDoc(TimestampMixin, Base):
    """Read-model: the job fields the assistant reasons over."""

    __tablename__ = "job_docs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    required_skills: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    mandatory_skills: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    extracted_keywords: Mapped[list[str]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    hiring_stages: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    min_experience_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recruiter_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)


class CandidateDoc(TimestampMixin, Base):
    """Read-model: the candidate profile (+ truncated resume text when published)."""

    __tablename__ = "candidate_docs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    headline: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    skills: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    experience_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resume_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class ScoreDoc(Base):
    """Read-model: the skills-match score of an application (application.scored)."""

    __tablename__ = "score_docs"

    application_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    matched_skills: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)


class AssistantTask(TimestampMixin, Base):
    """A non-blocking assistant request, executed by the background worker."""

    __tablename__ = "assistant_tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    # pending | running | succeeded | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    input: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict)
    result: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    owner_role: Mapped[str] = mapped_column(String(32), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AssistantInteraction(Base):
    """One finished assistant run (the source of the assistant.query event)."""

    __tablename__ = "assistant_interactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # sync | stream | async
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # succeeded | failed
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
