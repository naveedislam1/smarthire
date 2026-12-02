"""Kafka consumer that records a notification per application lifecycle event.

Runs as a background task inside the notifications service. This is a *terminal*
consumer: it records + "sends" a notification and emits nothing. Unknown event
types are ignored so the loop stays resilient to new/irrelevant events.
"""

import uuid

from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    TOPIC_APPLICATION,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger

from app.database import SessionFactory
from app.models import Notification
from app.repository import NotificationRepository
from app.sender import LogSender

logger = get_logger(__name__)

CONSUMER_GROUP = "notifications"

sender = LogSender()


def _build_notification(env: EventEnvelope) -> Notification | None:
    data = env.data
    candidate_id = uuid.UUID(data["candidate_id"])

    if env.type == APPLICATION_CREATED:
        return Notification(
            candidate_id=candidate_id,
            type="application_received",
            message=f"Application received for job {data['job_id']}.",
        )
    if env.type == APPLICATION_STAGE_CHANGED:
        return Notification(
            candidate_id=candidate_id,
            type="stage_changed",
            message=f"Your application {data['id']} moved to {data['status']}.",
        )
    if env.type == APPLICATION_WITHDRAWN:
        return Notification(
            candidate_id=candidate_id,
            type="withdrawn",
            message=f"Your application {data['id']} was withdrawn.",
        )
    return None


async def handle_event(env: EventEnvelope) -> None:
    notification = _build_notification(env)
    if notification is None:  # unknown / irrelevant event type — ignore
        return

    async with SessionFactory() as session:
        notification = await NotificationRepository(session).create(notification)

    await sender.send(notification)


async def run_notifications_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_APPLICATION],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
