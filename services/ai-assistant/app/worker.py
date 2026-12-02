"""Background worker that executes queued assistant tasks (``?mode=async``).

Tasks are durable rows in ``assistant_tasks``, so a restart loses nothing:
pending tasks are simply picked up again, and a task left ``running`` by a dead
process is put back to ``pending`` once its lease expires (and failed for good
after ``MAX_ATTEMPTS``). Claiming uses ``SELECT … FOR UPDATE SKIP LOCKED`` so
several replicas can share the queue on Postgres.

The worker runs inside the service process as asyncio tasks; the LLM call is
I/O-bound, so a handful of concurrent slots keeps recruiters' long operations
off the request path without a separate broker.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, timedelta

from smarthire_common.logging import get_logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.metrics import ASSISTANT_TASKS
from app.models import AssistantTask
from app.service import AssistantService

logger = get_logger(__name__)

MAX_ATTEMPTS = 3


class TaskWorker:
    def __init__(
        self,
        service: AssistantService,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        concurrency: int = 2,
        poll_seconds: float = 2.0,
        lease_seconds: int = 900,
    ) -> None:
        self.service = service
        self.session_factory = session_factory
        self.concurrency = max(1, concurrency)
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self._wake = asyncio.Event()
        self._claim_lock = asyncio.Lock()

    def notify(self) -> None:
        """Wake an idle slot right away (called after a task is submitted)."""
        self._wake.set()

    async def requeue_stale(self) -> int:
        """Return abandoned ``running`` tasks to the queue (or fail them)."""
        cutoff = datetime.now(UTC) - timedelta(seconds=self.lease_seconds)
        async with self.session_factory() as session:
            failed = await session.execute(
                update(AssistantTask)
                .where(
                    AssistantTask.status == "running",
                    AssistantTask.started_at < cutoff,
                    AssistantTask.attempts >= MAX_ATTEMPTS,
                )
                .values(
                    status="failed",
                    error="Task abandoned after repeated attempts.",
                    finished_at=datetime.now(UTC),
                )
            )
            requeued = await session.execute(
                update(AssistantTask)
                .where(AssistantTask.status == "running", AssistantTask.started_at < cutoff)
                .values(status="pending")
            )
            await session.commit()
        if requeued.rowcount:
            logger.warning("Requeued %d abandoned assistant task(s)", requeued.rowcount)
            ASSISTANT_TASKS.labels("*", "requeued").inc(requeued.rowcount)
        if failed.rowcount:
            logger.error("Failed %d assistant task(s) after %d attempts", failed.rowcount,
                         MAX_ATTEMPTS)
        return int(requeued.rowcount or 0)

    async def claim_one(self) -> uuid.UUID | None:
        async with self._claim_lock, self.session_factory() as session:
            task = (
                await session.scalars(
                    select(AssistantTask)
                    .where(AssistantTask.status == "pending")
                    .order_by(AssistantTask.created_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).first()
            if task is None:
                return None
            task.status = "running"
            task.started_at = datetime.now(UTC)
            task.attempts = (task.attempts or 0) + 1
            await session.commit()
            return task.id

    async def run_once(self) -> bool:
        """Claim and execute one task. Returns False when the queue is empty."""
        task_id = await self.claim_one()
        if task_id is None:
            return False
        await self.service.execute_task(task_id)
        return True

    async def _slot(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if await self.run_once():
                    continue
            except Exception:
                logger.exception("Assistant worker pass failed")
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_seconds)

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("Assistant task worker starting (%d slots)", self.concurrency)
        try:
            await self.requeue_stale()
        except Exception:
            logger.exception("Could not requeue stale assistant tasks")

        async def janitor() -> None:
            while not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=max(30.0, self.poll_seconds))
                if not stop.is_set():
                    with contextlib.suppress(Exception):
                        await self.requeue_stale()

        await asyncio.gather(janitor(), *(self._slot(stop) for _ in range(self.concurrency)))
        logger.info("Assistant task worker stopped")
