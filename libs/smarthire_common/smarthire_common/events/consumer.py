"""Kafka consumer loop: retries, a dead-letter topic, and at-least-once delivery.

How a message is handled:

1. It is parsed and passed to the handler. A failing handler is retried a few
   times with exponential backoff (a DB blip or a not-yet-arrived read-model).
2. If it still fails — or the message can't even be parsed — it is published to
   ``TOPIC_DEAD_LETTER`` as a ``system.dead_lettered`` event that keeps the
   original event and the error, so it can be inspected and replayed.
3. Only then is the offset committed (auto-commit is off). If the dead-letter
   publish itself fails, the offset is *not* committed: the consumer seeks back
   and tries the same message again, so nothing is silently dropped.

Delivery is therefore at-least-once; handlers must be idempotent (they are).
Messages are processed one at a time and fetched in small batches, so a slow or
failing downstream makes the consumer lag (visible as consumer lag) rather than
pile work up in memory — that is the backpressure.

If the broker is unavailable the loop reconnects with backoff instead of crashing,
so a consumer can start before Kafka is ready and catch up once it is.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

from smarthire_common.events import (
    EVENT_DEAD_LETTERED,
    TOPIC_DEAD_LETTER,
    EventEnvelope,
)
from smarthire_common.events.tracing import consume_span, current_trace_context
from smarthire_common.logging import get_logger
from smarthire_common.metrics import (
    EVENT_HANDLE_SECONDS,
    EVENT_HANDLER_FAILURES,
    EVENTS_CONSUMED,
    EVENTS_DEAD_LETTERED,
)

logger = get_logger(__name__)

Handler = Callable[[EventEnvelope], Awaitable[None]]
DeadLetter = Callable[[EventEnvelope], Awaitable[None]]

DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_BACKOFF_SECONDS = 0.5
MAX_POLL_RECORDS = 50


def dead_letter_envelope(
    *, topic: str, group: str, error: BaseException, attempts: int, original
) -> EventEnvelope:
    """Wrap a failed message as a ``system.dead_lettered`` event."""
    if isinstance(original, EventEnvelope):
        original_event: dict | str = original.model_dump(mode="json")
    else:
        original_event = (
            original.decode("utf-8", "replace") if isinstance(original, bytes) else str(original)
        )
    return EventEnvelope(
        type=EVENT_DEAD_LETTERED,
        data={
            "original_topic": topic,
            "consumer_group": group,
            "error": f"{type(error).__name__}: {error}"[:2000],
            "attempts": attempts,
            "original_event": original_event,
        },
        trace=current_trace_context(),
    )


async def process_record(
    value: bytes,
    *,
    topic: str,
    group: str,
    handler: Handler,
    dead_letter: DeadLetter,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
) -> str:
    """Handle one Kafka record. Returns ``ok``, ``dead_lettered`` or ``dropped``.

    Raises only if the dead-letter publish fails — the caller must then leave
    the offset uncommitted and retry the record.
    """
    try:
        envelope = EventEnvelope.model_validate_json(value)
    except Exception as exc:  # unreadable: retrying can't help
        logger.error("Unreadable message on %s (group %s): %s", topic, group, exc)
        if topic == TOPIC_DEAD_LETTER:
            EVENTS_CONSUMED.labels(group, "unreadable", "dropped").inc()
            return "dropped"
        await dead_letter(
            dead_letter_envelope(topic=topic, group=group, error=exc, attempts=0, original=value)
        )
        EVENTS_DEAD_LETTERED.labels(group, topic).inc()
        EVENTS_CONSUMED.labels(group, "unreadable", "dead_lettered").inc()
        return "dead_lettered"

    started = time.perf_counter()
    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            with consume_span(
                event_type=envelope.type,
                event_id=str(envelope.event_id),
                topic=topic,
                group=group,
                carrier=envelope.trace,
            ) as span:
                span.set_attribute("smarthire.attempt", attempt)
                await handler(envelope)
            EVENT_HANDLE_SECONDS.labels(group, envelope.type).observe(
                time.perf_counter() - started
            )
            EVENTS_CONSUMED.labels(group, envelope.type, "ok").inc()
            return "ok"
        except Exception as exc:
            last_error = exc
            EVENT_HANDLER_FAILURES.labels(group, envelope.type).inc()
            logger.warning(
                "Handler failed for %s %s (group %s, attempt %d/%d): %s",
                envelope.type, envelope.event_id, group, attempt, max_attempts, exc,
            )
            if attempt < max_attempts:
                await asyncio.sleep(backoff_seconds * 2 ** (attempt - 1))

    EVENT_HANDLE_SECONDS.labels(group, envelope.type).observe(time.perf_counter() - started)
    assert last_error is not None
    if topic == TOPIC_DEAD_LETTER:
        # Never dead-letter a dead-letter event: that would loop forever.
        logger.error("Dropping dead-letter event %s: %s", envelope.event_id, last_error)
        EVENTS_CONSUMED.labels(group, envelope.type, "dropped").inc()
        return "dropped"
    await dead_letter(
        dead_letter_envelope(
            topic=topic, group=group, error=last_error, attempts=max_attempts, original=envelope
        )
    )
    logger.error(
        "Dead-lettered %s %s (group %s) after %d attempts: %s",
        envelope.type, envelope.event_id, group, max_attempts, last_error,
    )
    EVENTS_DEAD_LETTERED.labels(group, topic).inc()
    EVENTS_CONSUMED.labels(group, envelope.type, "dead_lettered").inc()
    return "dead_lettered"


async def run_consumer(
    *,
    bootstrap_servers: str,
    topics: list[str],
    group_id: str,
    handler: Handler,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
) -> None:
    while True:
        consumer = AIOKafkaConsumer(
            *topics,
            bootstrap_servers=bootstrap_servers,
            group_id=group_id,
            auto_offset_reset="earliest",
            enable_auto_commit=False,
            max_poll_records=MAX_POLL_RECORDS,
        )
        producer = AIOKafkaProducer(bootstrap_servers=bootstrap_servers)
        try:
            await consumer.start()
            await producer.start()
        except Exception as exc:
            logger.warning("Consumer '%s' cannot reach Kafka (%s); retrying…", group_id, exc)
            await consumer.stop()
            await producer.stop()
            await asyncio.sleep(3)
            continue

        async def dead_letter(env: EventEnvelope, _producer=producer) -> None:
            await _producer.send_and_wait(TOPIC_DEAD_LETTER, env.model_dump_json().encode())

        logger.info("Consumer '%s' subscribed to %s", group_id, topics)
        try:
            async for msg in consumer:
                tp = TopicPartition(msg.topic, msg.partition)
                try:
                    await process_record(
                        msg.value,
                        topic=msg.topic,
                        group=group_id,
                        handler=handler,
                        dead_letter=dead_letter,
                        max_attempts=max_attempts,
                        backoff_seconds=backoff_seconds,
                    )
                except Exception as exc:
                    # Couldn't even dead-letter it: keep the offset, retry later.
                    logger.error(
                        "Consumer '%s' could not dead-letter offset %s on %s (%s); "
                        "will retry the same message",
                        group_id, msg.offset, tp, exc,
                    )
                    consumer.seek(tp, msg.offset)
                    await asyncio.sleep(5)
                    continue
                await consumer.commit({tp: msg.offset + 1})
        except Exception as exc:
            logger.warning("Consumer '%s' dropped (%s); reconnecting…", group_id, exc)
        finally:
            await consumer.stop()
            await producer.stop()
        await asyncio.sleep(1)
