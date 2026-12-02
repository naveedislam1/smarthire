"""Starts the publishing workflow from the jobs API.

Behind a small protocol so the API can depend on it and tests can substitute a
fake that records calls instead of contacting Temporal.

The client carries OpenTelemetry's Temporal interceptor, so the workflow and its
activities are traced as children of the HTTP request that started them.
"""

import uuid
from typing import Protocol

from smarthire_common.logging import get_logger
from temporalio.client import Client

from app.config import settings
from app.publishing.constants import WORKFLOW_NAME

logger = get_logger(__name__)


def tracing_interceptors() -> list:
    try:
        from temporalio.contrib.opentelemetry import TracingInterceptor

        return [TracingInterceptor()]
    except Exception as exc:  # tracing must never block publishing
        logger.warning("Temporal tracing disabled: %s", exc)
        return []


async def connect_temporal() -> Client:
    return await Client.connect(
        settings.temporal_host,
        namespace=settings.temporal_namespace,
        interceptors=tracing_interceptors(),
    )


class JobPublisher(Protocol):
    async def start(self, job_id: str) -> None: ...


class TemporalPublisher:
    def __init__(self) -> None:
        self._client: Client | None = None

    async def start(self, job_id: str) -> None:
        if self._client is None:
            self._client = await connect_temporal()
        # A fresh id per run: a job is re-processed whenever its content changes.
        await self._client.start_workflow(
            WORKFLOW_NAME,
            job_id,
            id=f"publish-{job_id}-{uuid.uuid4().hex[:8]}",
            task_queue=settings.temporal_task_queue,
        )
        logger.info("Started publishing workflow for job %s", job_id)


_publisher = TemporalPublisher()


def get_temporal_publisher() -> JobPublisher:
    return _publisher
