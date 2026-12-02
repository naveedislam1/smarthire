"""Carry trace context across Kafka so an event's consumers join its trace.

The producer side stores the current W3C trace context in
``EventEnvelope.trace`` when the event is staged in the outbox (while the
request's span is still active). The consumer side starts a CONSUMER span whose
parent is that context. With no tracer provider configured (tests, or tracing
off) every call here is a cheap no-op.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

_tracer = trace.get_tracer("smarthire.events")


def current_trace_context() -> dict[str, str]:
    """The active trace context as a W3C carrier (empty when not tracing)."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


@contextmanager
def consume_span(
    *, event_type: str, event_id: str, topic: str, group: str, carrier: dict[str, str]
) -> Iterator[trace.Span]:
    """A CONSUMER span for handling one event, parented on its producer's trace."""
    ctx = propagate.extract(carrier or {})
    with _tracer.start_as_current_span(
        f"consume {event_type}",
        context=ctx,
        kind=SpanKind.CONSUMER,
        attributes={
            "messaging.system": "kafka",
            "messaging.destination.name": topic,
            "messaging.consumer.group.name": group,
            "messaging.message.id": event_id,
            "smarthire.event.type": event_type,
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise


@contextmanager
def publish_span(*, event_type: str, topic: str, carrier: dict[str, str]) -> Iterator[None]:
    """A PRODUCER span for the outbox relay's publish, in the event's own trace."""
    ctx = propagate.extract(carrier or {})
    with _tracer.start_as_current_span(
        f"publish {event_type}",
        context=ctx,
        kind=SpanKind.PRODUCER,
        attributes={"messaging.system": "kafka", "messaging.destination.name": topic},
    ):
        yield
