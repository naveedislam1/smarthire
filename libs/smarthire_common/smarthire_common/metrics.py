"""Prometheus metrics for background work (event consumers, outbox, workflows).

HTTP metrics come from ``prometheus-fastapi-instrumentator``; these cover what
happens *off* the request path. They live in the default registry, so the same
``/metrics`` endpoint every service already exposes serves them too. A process
without a web app (the Temporal worker) calls :func:`serve_metrics`.
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram, start_http_server

from smarthire_common.logging import get_logger

logger = get_logger(__name__)

EVENTS_CONSUMED = Counter(
    "smarthire_events_consumed_total",
    "Events handled by a consumer, by outcome (ok | dead_lettered | dropped).",
    ["group", "event_type", "outcome"],
)
EVENT_HANDLER_FAILURES = Counter(
    "smarthire_event_handler_failures_total",
    "Failed handler attempts (each retry counts once).",
    ["group", "event_type"],
)
EVENT_HANDLE_SECONDS = Histogram(
    "smarthire_event_handle_seconds",
    "Time to handle one event, including retries.",
    ["group", "event_type"],
)
EVENTS_DEAD_LETTERED = Counter(
    "smarthire_events_dead_lettered_total",
    "Events moved to the dead-letter topic after retries ran out.",
    ["group", "topic"],
)
OUTBOX_PUBLISHED = Counter(
    "smarthire_outbox_published_total",
    "Outbox rows published to Kafka.",
    ["topic"],
)
OUTBOX_PUBLISH_FAILURES = Counter(
    "smarthire_outbox_publish_failures_total",
    "Outbox rows that failed to publish (retried on the next relay pass).",
    ["topic"],
)
WORKFLOW_RUNS = Counter(
    "smarthire_workflow_runs_total",
    "Workflow runs finished, by outcome (ready | failed).",
    ["workflow", "outcome"],
)
ACTIVITY_FAILURES = Counter(
    "smarthire_workflow_activity_failures_total",
    "Workflow activity attempts that raised (Temporal retries them).",
    ["activity"],
)


def serve_metrics(port: int) -> None:
    """Expose ``/metrics`` on ``port`` for a process that has no web app."""
    try:
        start_http_server(port)
        logger.info("Metrics served on :%s/metrics", port)
    except OSError as exc:  # port taken (e.g. two workers on one host) → no metrics
        logger.warning("Could not serve metrics on :%s (%s)", port, exc)
