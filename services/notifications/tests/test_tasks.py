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
