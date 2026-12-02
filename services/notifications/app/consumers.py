"""Kafka consumer: one notification (and email) per application lifecycle event.

Runs as a background task inside the notifications service.

* ``user.registered`` / ``candidate.upserted`` keep the ``Contact`` read-model
  (who to email) current.
* ``application.*`` events create a ``Notification`` and email it.

Idempotent: a notification is keyed by the event's ``event_id``, so a redelivered
event does not create a second notification. If the email failed last time
(``email_status`` still ``pending``), the redelivery sends it; if it was sent, the
redelivery does nothing. A send failure raises, so the shared consumer retries and
finally dead-letters the event — it is never silently lost.

With ``EMAIL_DELIVERY=celery`` the consumer only records the notification and
queues ``deliver_notification`` on RabbitMQ; the Celery worker sends it.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_INTERVIEW_SCHEDULED,
    APPLICATION_INTERVIEW_UPDATED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    CANDIDATE_UPSERTED,
    TOPIC_APPLICATION,
    TOPIC_CANDIDATE,
    TOPIC_USER,
    USER_REGISTERED,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database import SessionFactory
from app.models import (
    EMAIL_DISABLED,
    EMAIL_NO_ADDRESS,
    EMAIL_PENDING,
    EMAIL_SENT,
    Contact,
    Notification,
)
from app.sender import build_sender
from app.tasks import deliver_notification

logger = get_logger(__name__)

CONSUMER_GROUP = "notifications"

sender = build_sender(settings)


def _job_label(data: dict) -> str:
    title = data.get("job_title")
    return f'"{title}"' if title else f"job {data['job_id']}"


def _build_notification(env: EventEnvelope) -> Notification | None:
    data = env.data
    candidate_id = uuid.UUID(data["candidate_id"])
    job = _job_label(data)

    if env.type == APPLICATION_CREATED:
        kind, subject = "application_received", "Application received"
        message = f"We received your application for {job}."
    elif env.type == APPLICATION_STAGE_CHANGED:
        status = data["status"]
        kind = "stage_changed"
        subject = f"Your application moved to {status}"
        message = f"Your application for {job} moved to {status}."
        if data.get("stage"):
            message = f"Your application for {job} moved to {data['stage']} ({status})."
    elif env.type == APPLICATION_WITHDRAWN:
        kind, subject = "withdrawn", "Application withdrawn"
        message = f"Your application for {job} was withdrawn."
    elif env.type == APPLICATION_INTERVIEW_SCHEDULED:
        kind, subject = "interview_scheduled", "Interview scheduled"
        message = (
            f"Interview round {data.get('round', 1)} for {job} is scheduled for "
            f"{data.get('scheduled_at')}."
        )
    elif env.type == APPLICATION_INTERVIEW_UPDATED:
        kind = "interview_updated"
        state = data.get("interview_status", "updated")
        subject = f"Interview {state}"
        message = f"Interview round {data.get('round', 1)} for {job} is now {state}"
        if state == "scheduled":  # rescheduled
            message += f" for {data.get('scheduled_at')}"
        message += "."
    else:
        return None
    return Notification(
        event_id=env.event_id,
        candidate_id=candidate_id,
        type=kind,
        subject=subject,
        message=message,
        email_status=EMAIL_PENDING,
    )


async def _upsert_contact(session, user_id: uuid.UUID, email: str, name: str | None) -> None:
    contact = await session.get(Contact, user_id)
    if contact is None:
        session.add(Contact(id=user_id, email=email, full_name=name))
    else:
        contact.email = email
        if name:
            contact.full_name = name
    await session.commit()


async def handle_event(env: EventEnvelope) -> None:
    async with SessionFactory() as session:
        if env.type in (USER_REGISTERED, CANDIDATE_UPSERTED):
            email = env.data.get("email")
            if email:
                await _upsert_contact(
                    session, uuid.UUID(env.data["id"]), email, env.data.get("full_name")
                )
            return

        notification = await session.scalar(
            select(Notification).where(Notification.event_id == env.event_id)
        )
        if notification is None:
            notification = _build_notification(env)
            if notification is None:  # unknown / irrelevant event type — ignore
                return
            session.add(notification)
            try:
                await session.commit()
            except IntegrityError:  # a concurrent delivery created it first
                await session.rollback()
                return

        if notification.email_status != EMAIL_PENDING:
            return  # already delivered (or nothing to deliver)
        if settings.email_delivery == "celery":
            # Hand the email to a Celery worker (RabbitMQ); it retries on its own.
            # If the broker is down the row simply stays ``pending`` and the
            # requeue sweeper below picks it up — the event must not fail (it would
            # be retried and then dead-lettered although the notification exists).
            await _enqueue(notification.id)
            return
        await _deliver(session, notification)


async def _deliver(session, notification: Notification) -> None:
    contact = await session.get(Contact, notification.candidate_id)
    to = contact.email if contact else None
    if sender.sends_email and not to:
        logger.warning(
            "No email on file for candidate %s; notification %s kept in-app only",
            notification.candidate_id,
            notification.id,
        )
        notification.email_status = EMAIL_NO_ADDRESS
        await session.commit()
        return

    # Raises on failure → the consumer retries; the row stays "pending".
    await sender.send(to=to, subject=notification.subject, body=notification.message)
    notification.email_status = EMAIL_SENT if sender.sends_email else EMAIL_DISABLED
    notification.emailed_at = datetime.now(UTC) if sender.sends_email else None
    await session.commit()


async def _enqueue(notification_id: uuid.UUID) -> bool:
    """Queue the email task without blocking the event loop or failing the caller."""
    try:
        await asyncio.to_thread(deliver_notification.delay, str(notification_id))
        return True
    except Exception as exc:  # noqa: BLE001 - broker down; sweeper retries later
        logger.warning("Could not queue email for %s (broker down?): %s", notification_id, exc)
        return False


async def requeue_pending(older_than_seconds: float = 60, limit: int = 200) -> int:
    """Re-queue emails whose task never reached the broker (e.g. RabbitMQ was down
    when the event arrived). Tasks are idempotent, so a duplicate is harmless."""
    cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
    async with SessionFactory() as session:
        ids = (
            await session.scalars(
                select(Notification.id)
                .where(Notification.email_status == EMAIL_PENDING, Notification.created_at < cutoff)
                .order_by(Notification.created_at)
                .limit(limit)
            )
        ).all()
    queued = 0
    for notification_id in ids:
        if not await _enqueue(notification_id):
            break  # broker still down; try again next pass
        queued += 1
    if queued:
        logger.info("Re-queued %d pending email(s)", queued)
    return queued


async def run_requeue_loop(interval_seconds: float = 30) -> None:
    if settings.email_delivery != "celery":
        return
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await requeue_pending()
        except Exception:  # noqa: BLE001 - never let the sweeper die
            logger.exception("Requeue pass failed")


async def run_notifications_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_APPLICATION, TOPIC_USER, TOPIC_CANDIDATE],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
