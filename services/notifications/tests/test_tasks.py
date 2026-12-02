"""Celery delivery mode: the consumer queues, the task sends (idempotently)."""

import uuid

import app.consumers as consumers
import app.tasks as tasks
from app.models import EMAIL_FAILED, EMAIL_PENDING, EMAIL_SENT, Contact, Notification
from smarthire_common.events import APPLICATION_CREATED, EventEnvelope
from sqlalchemy import select

from tests.test_consumers import FakeEmailSender, _data, factory  # noqa: F401


async def test_celery_mode_queues_instead_of_sending(factory, monkeypatch) -> None:  # noqa: F811
    queued: list[str] = []
    fake = FakeEmailSender()
    monkeypatch.setattr(consumers, "sender", fake)
    monkeypatch.setattr(consumers.settings, "email_delivery", "celery")
    monkeypatch.setattr(consumers.deliver_notification, "delay", queued.append)

    cid = uuid.uuid4()
    async with factory() as s:
        s.add(Contact(id=cid, email="ada@example.com"))
        await s.commit()
    await consumers.handle_event(EventEnvelope(type=APPLICATION_CREATED, data=_data(cid)))

    async with factory() as s:
        row = await s.scalar(select(Notification))
    assert queued == [str(row.id)]
    assert row.email_status == EMAIL_PENDING
    assert fake.sent == []  # the worker sends, not the consumer

    # The worker's task body: sends once, then is a no-op on a repeat.
    assert await tasks.deliver_by_id(row.id, session_factory=factory) == EMAIL_SENT
    assert await tasks.deliver_by_id(row.id, session_factory=factory) == EMAIL_SENT
    assert len(fake.sent) == 1
    assert fake.sent[0][0] == "ada@example.com"


async def test_giving_up_marks_failed(factory) -> None:  # noqa: F811
    async with factory() as s:
        row = Notification(
            event_id=uuid.uuid4(),
            candidate_id=uuid.uuid4(),
            type="x",
            subject="s",
            message="m",
            email_status=EMAIL_PENDING,
        )
        s.add(row)
        await s.commit()
    await tasks.mark_failed(row.id, session_factory=factory)
    async with factory() as s:
        assert (await s.get(Notification, row.id)).email_status == EMAIL_FAILED


def test_task_is_registered_with_retries() -> None:
    task = tasks.celery_app.tasks["notifications.deliver"]
    assert task.max_retries == tasks.settings.email_max_retries
    assert tasks.celery_app.conf.task_acks_late is True


async def test_stale_pending_emails_are_requeued(factory, monkeypatch) -> None:  # noqa: F811
    """RabbitMQ was down when the event arrived: the row stayed pending and the
    sweeper re-queues it. Fresh rows and already-sent rows are left alone."""
    from datetime import UTC, datetime, timedelta

    queued: list[str] = []
    monkeypatch.setattr(consumers, "SessionFactory", factory)
    monkeypatch.setattr(consumers.deliver_notification, "delay", queued.append)
    old = datetime.now(UTC) - timedelta(minutes=10)
    ids = {}
    async with factory() as s:
        for name, status, created in [
            ("stale", EMAIL_PENDING, old),
            ("fresh", EMAIL_PENDING, datetime.now(UTC)),
            ("sent", EMAIL_SENT, old),
        ]:
            n = Notification(
                candidate_id=uuid.uuid4(),
                type="application_received",
                subject=name,
                message=name,
                email_status=status,
                created_at=created,
            )
            s.add(n)
            await s.flush()
            ids[name] = str(n.id)
        await s.commit()

    assert await consumers.requeue_pending(older_than_seconds=60) == 1
    assert queued == [ids["stale"]]


async def test_broker_outage_does_not_fail_the_event(factory, monkeypatch) -> None:  # noqa: F811
    """If the broker is down, the consumer keeps the notification (pending) instead
    of raising — so the Kafka event is not retried and dead-lettered."""
    monkeypatch.setattr(consumers, "SessionFactory", factory)
    monkeypatch.setattr(consumers.settings, "email_delivery", "celery")

    def broker_down(_: str) -> None:
        raise ConnectionError("rabbitmq unreachable")

    monkeypatch.setattr(consumers.deliver_notification, "delay", broker_down)
    cid = uuid.uuid4()
    async with factory() as s:
        s.add(Contact(id=cid, email="ada@example.com"))
        await s.commit()
    await consumers.handle_event(EventEnvelope(type=APPLICATION_CREATED, data=_data(cid)))
    async with factory() as s:
        row = await s.scalar(select(Notification))
    assert row is not None and row.email_status == EMAIL_PENDING
    assert await consumers.requeue_pending(older_than_seconds=-1) == 0  # broker still down
