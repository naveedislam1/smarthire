"""Celery tasks (broker: RabbitMQ) — email delivery off the Kafka consumer path.

Run the worker with::

    celery -A app.tasks worker --loglevel=INFO --concurrency=4

``deliver_notification`` loads the notification, emails it, and records the
result. A failure is retried with exponential backoff (``EMAIL_MAX_RETRIES``);
after the last retry the notification is marked ``failed``. Tasks are acked only
after they finish (``acks_late``), so a worker crash re-queues the message, and
delivery is idempotent — a notification already sent is skipped.
"""

from __future__ import annotations

import asyncio
import uuid

from celery import Celery
from smarthire_common.logging import get_logger

from app.config import settings

logger = get_logger(__name__)

celery_app = Celery("notifications", broker=settings.celery_broker_url)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_queue="notifications.email",
    broker_connection_retry_on_startup=True,
    # Fail fast when the broker is down so the Kafka consumer is never stuck on it.
    broker_connection_timeout=2,
    task_publish_retry_policy={
        "max_retries": 1,
        "interval_start": 0,
        "interval_step": 0.2,
        "interval_max": 0.5,
    },
)


async def deliver_by_id(notification_id: uuid.UUID, *, session_factory=None) -> str:
    """Send one notification's email → its resulting ``email_status``."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.consumers import _deliver
    from app.models import EMAIL_PENDING, Notification

    engine = None
    if session_factory is None:
        # A fresh engine per task: each task runs in its own event loop.
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            notification = await session.get(Notification, notification_id)
            if notification is None:
                logger.warning("Notification %s no longer exists", notification_id)
                return "missing"
            if notification.email_status != EMAIL_PENDING:
                return notification.email_status  # already handled
            await _deliver(session, notification)
            return notification.email_status
    finally:
        if engine is not None:
            await engine.dispose()


async def mark_failed(notification_id: uuid.UUID, *, session_factory=None) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models import EMAIL_FAILED, EMAIL_PENDING, Notification

    engine = None
    if session_factory is None:
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            notification = await session.get(Notification, notification_id)
            if notification is not None and notification.email_status == EMAIL_PENDING:
                notification.email_status = EMAIL_FAILED
                await session.commit()
    finally:
        if engine is not None:
            await engine.dispose()


@celery_app.task(
    bind=True,
    name="notifications.deliver",
    autoretry_for=(Exception,),
    retry_backoff=2,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=settings.email_max_retries,
)
def deliver_notification(self, notification_id: str) -> str:
    try:
        return asyncio.run(deliver_by_id(uuid.UUID(notification_id)))
    except Exception:
        if self.request.retries >= self.max_retries:
            logger.exception("Giving up on email for notification %s", notification_id)
            asyncio.run(mark_failed(uuid.UUID(notification_id)))
        raise
