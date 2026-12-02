"""Analytics fact tables + an event-dedup table.

This service is a **terminal consumer**: it projects events from every domain
into denormalized fact tables, then computes Part A metrics on query. There is
no outbox/publisher here — analytics never emits events.

``ProcessedEvent`` makes every handler idempotent: a handler records the
``event_id`` it just applied in the *same* commit, so a redelivered event is a
no-op.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ProcessedEvent(Base):
    """Dedup ledger — one row per applied event (idempotency)."""

    __tablename__ = "processed_events"

    event_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


class UserFact(Base):
    """One row per registered user (fed by ``user.registered``)."""

    __tablename__ = "user_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)


class CandidateFact(Base):
    """One row per existing candidate (fed by ``candidate.*``)."""

    __tablename__ = "candidate_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


class JobFact(Base):
    """One row per job with its latest status (fed by ``job.*``)."""

    __tablename__ = "job_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)


class ApplicationFact(Base):
    """One row per application with funnel timestamps (fed by ``application.*``)."""

    __tablename__ = "application_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    hired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reached_interview: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )


class AssistantFact(Base):
    """One AI assistant query/summary (fed by ``assistant.query``)."""

    __tablename__ = "assistant_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # the interaction id
    kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SystemErrorFact(Base):
    """A background task that failed for good: an event a consumer dead-lettered
    after its retries ran out (fed by ``system.dead_lettered``)."""

    __tablename__ = "system_error_facts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # the DLQ event's id
    original_topic: Mapped[str] = mapped_column(String(128), nullable=False)
    consumer_group: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    error: Mapped[str] = mapped_column(String, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
