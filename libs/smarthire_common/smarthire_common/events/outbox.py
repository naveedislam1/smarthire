"""Simple transactional outbox helpers.

Services that own data should `stage_event(session, topic, envelope)` before
committing state. A background relay (`run_outbox_relay`) scans unpublished rows
and attempts to publish them via the existing Kafka publisher. On success each
row is marked published so the relay is idempotent.

This implementation keeps things intentionally small and Postgres-friendly
(`SELECT ... FOR UPDATE SKIP LOCKED`) to allow parallel relays in clustered
deployments.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Select,
    String,
    select,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from smarthire_common.database import Base
from smarthire_common.events import EventEnvelope
from smarthire_common.events.tracing import current_trace_context, publish_span
from smarthire_common.logging import get_logger
from smarthire_common.metrics import OUTBOX_PUBLISH_FAILURES, OUTBOX_PUBLISHED

logger = get_logger(__name__)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    topic: Mapped[str] = mapped_column(String, nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)


async def stage_event(session: AsyncSession, topic: str, envelope: EventEnvelope) -> None:
    """Persist an event to the outbox within the caller's transaction.

    Call this before committing state so the event is durably stored when the
    transaction completes. The current trace context is captured here (the
    request's span is still active) so consumers join the same trace.
    """
    # Contract check at the producer: a payload that breaks its registered schema
    # fails here, inside the request, instead of in some consumer later.
    from smarthire_common.events.schemas import validate_event

    validate_event(envelope, topic)
    if not envelope.trace:
        envelope.trace = current_trace_context()
    out = OutboxEvent(
        topic=topic,
        event_id=envelope.event_id,
        type=envelope.type,
        payload=envelope.model_dump(mode="json"),
    )
    session.add(out)


async def stage_and_commit(
    session: AsyncSession, topic: str, envelope: EventEnvelope
) -> None:
    """Stage an event **and commit** — the state change and the event together.

    Callers make their state change on ``session`` *without* committing (repos
    ``flush`` instead), then call this: one commit persists both the state and the
    outbox row, so there is no window where one exists without the other.
    """
    await stage_event(session, topic, envelope)
    await session.commit()


async def _fetch_pending(session: AsyncSession, limit: int = 100) -> list[OutboxEvent]:
    stmt: Select = (
        select(OutboxEvent)
        .where(OutboxEvent.published == False)  # noqa: E712 - intentional
        .order_by(OutboxEvent.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.scalars(stmt)
    return list(result.all())


async def relay_once(session_factory: async_sessionmaker[AsyncSession], publisher) -> int:
    """Run one pass: publish a batch of unpublished events.

    Returns the number of events published in this pass.
    """
    async with session_factory() as session:
        async with session.begin():
            pending = await _fetch_pending(session)
            if not pending:
                return 0
            sent = 0
            for ev in pending:
                envelope = EventEnvelope(**ev.payload)
                with publish_span(
                    event_type=envelope.type, topic=ev.topic, carrier=envelope.trace
                ):
                    ok = await publisher.try_publish(ev.topic, envelope)
                if ok:
                    ev.published = True
                    ev.published_at = datetime.now(UTC)
                    sent += 1
                    OUTBOX_PUBLISHED.labels(ev.topic).inc()
                else:
                    OUTBOX_PUBLISH_FAILURES.labels(ev.topic).inc()
            # commit will persist published flags
        return sent


async def run_outbox_relay(
    session_factory: async_sessionmaker[AsyncSession],
    publisher,
    *,
    interval_seconds: float = 1.0,
    shutdown_event: asyncio.Event | None = None,
) -> None:
    """Background relay loop.

    The loop wakes every `interval_seconds` and processes any pending events.
    A friendly `shutdown_event` may be supplied so callers can gracefully stop
    the loop.
    """
    stop_event = shutdown_event or asyncio.Event()
    logger.info("Outbox relay starting")
    try:
        while not stop_event.is_set():
            try:
                sent = await relay_once(session_factory, publisher)
                if sent == 0:
                    # back-off if there's no work
                    await asyncio.sleep(interval_seconds)
                else:
                    # small pause to yield between batches
                    await asyncio.sleep(0)
            except Exception as exc:
                logger.exception("Outbox relay pass failed: %s", exc)
                await asyncio.sleep(max(1.0, interval_seconds))
    finally:
        logger.info("Outbox relay stopped")
