"""Temporal worker for the jobs service. Run: uv run python -m app.worker

Observability: traces (Temporal interceptor → the HTTP request that started the
workflow is the parent), and Prometheus metrics on ``worker_metrics_port``
(workflow outcomes, activity failures, outbox publishing).
"""

import asyncio

from smarthire_common.events import run_outbox_relay
from smarthire_common.logging import configure_logging, get_logger
from smarthire_common.metrics import ACTIVITY_FAILURES, serve_metrics
from smarthire_common.observability import init_tracing
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    Worker,
)

from app.config import settings
from app.database import SessionFactory, engine
from app.events import publisher
from app.publishing.activities import (
    breakdown_job,
    extract_job_skills_keywords,
    mark_job_failed,
    mark_job_ready,
)
from app.publishing.temporal_client import connect_temporal
from app.publishing.workflows import JobPublishingWorkflow

logger = get_logger(__name__)


class _CountActivityFailures(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput):
        try:
            return await super().execute_activity(input)
        except Exception:
            ACTIVITY_FAILURES.labels(input.fn.__name__).inc()
            raise


class MetricsInterceptor(Interceptor):
    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _CountActivityFailures(next)


async def main() -> None:
    configure_logging(settings.log_level)
    init_tracing(
        f"{settings.service_name}-worker",
        settings.otel_exporter_otlp_endpoint if settings.otel_enabled else None,
        engine=engine,
    )
    serve_metrics(settings.worker_metrics_port)
    await publisher.start()  # activities emit job.* events on ready/failed
    stop_event = asyncio.Event()
    relay_task = asyncio.create_task(
        run_outbox_relay(SessionFactory, publisher, shutdown_event=stop_event)
    )
    client = await connect_temporal()  # carries the tracing interceptor
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[JobPublishingWorkflow],
        activities=[
            breakdown_job,
            extract_job_skills_keywords,
            mark_job_ready,
            mark_job_failed,
        ],
        interceptors=[MetricsInterceptor()],
    )
    logger.info("Jobs worker started on task queue '%s'", settings.temporal_task_queue)
    try:
        await worker.run()
    finally:
        stop_event.set()
        await relay_task
        await publisher.stop()


if __name__ == "__main__":
    asyncio.run(main())
