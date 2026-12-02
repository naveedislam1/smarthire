"""The consumer records one notification per application event and emails it."""

import uuid

import app.consumers as consumers
import pytest
from app.database import Base
from app.models import Contact, Notification
from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_INTERVIEW_SCHEDULED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    CANDIDATE_UPSERTED,
    USER_REGISTERED,
    EventEnvelope,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class FakeEmailSender:
    sends_email = True

    def __init__(self, fail_times: int = 0) -> None:
        self.sent: list[tuple[str | None, str, str]] = []
        self.fail_times = fail_times

    async def send(self, *, to, subject, body) -> None:
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("SMTP down")
        self.sent.append((to, subject, body))


@pytest.fixture
async def factory(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(consumers, "SessionFactory", f)
    yield f
    await engine.dispose()


@pytest.fixture
def email(monkeypatch) -> FakeEmailSender:
    fake = FakeEmailSender()
    monkeypatch.setattr(consumers, "sender", fake)
    return fake


def _data(candidate_id: uuid.UUID, status: str = "applied", **extra) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
        "candidate_id": str(candidate_id),
        "status": status,
        **extra,
    }


async def _rows(factory) -> list[Notification]:
    async with factory() as s:
        return list((await s.scalars(select(Notification))).all())


async def _only(factory) -> Notification:
    rows = await _rows(factory)
    assert len(rows) == 1
    return rows[0]


async def test_application_created(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid, job_title="Backend Engineer")
    await consumers.handle_event(EventEnvelope(type=APPLICATION_CREATED, data=data))

    row = await _only(factory)
    assert row.type == "application_received"
    assert row.candidate_id == cid
    assert row.message == 'We received your application for "Backend Engineer".'
    assert row.email_status == "disabled"  # default LogSender sends no email


async def test_application_stage_changed(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid, status="interview")
    await consumers.handle_event(EventEnvelope(type=APPLICATION_STAGE_CHANGED, data=data))

    row = await _only(factory)
    assert row.type == "stage_changed"
    assert row.message == f"Your application for job {data['job_id']} moved to interview."


async def test_application_withdrawn(factory) -> None:
    cid = uuid.uuid4()
    await consumers.handle_event(EventEnvelope(type=APPLICATION_WITHDRAWN, data=_data(cid)))
    assert (await _only(factory)).type == "withdrawn"


async def test_interview_scheduled(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid, round=2, scheduled_at="2026-12-10T10:00:00+00:00")
    await consumers.handle_event(
        EventEnvelope(type=APPLICATION_INTERVIEW_SCHEDULED, data=data)
    )
    row = await _only(factory)
    assert row.type == "interview_scheduled"
    assert "round 2" in row.message


async def test_unknown_event_ignored(factory) -> None:
    await consumers.handle_event(
        EventEnvelope(type="application.something_else", data=_data(uuid.uuid4()))
    )
    assert await _rows(factory) == []


async def test_redelivered_event_creates_one_notification(factory, email) -> None:
    cid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=USER_REGISTERED,
            data={"id": str(cid), "role": "candidate", "email": "c@example.com"},
        )
    )
    env = EventEnvelope(type=APPLICATION_CREATED, data=_data(cid))
    await consumers.handle_event(env)
    await consumers.handle_event(env)  # Kafka redelivery

    row = await _only(factory)
    assert row.email_status == "sent"
    assert len(email.sent) == 1
    assert email.sent[0][0] == "c@example.com"


async def test_failed_email_is_sent_on_redelivery(factory, monkeypatch) -> None:
    fake = FakeEmailSender(fail_times=1)
    monkeypatch.setattr(consumers, "sender", fake)
    cid = uuid.uuid4()
    async with factory() as s:
        s.add(Contact(id=cid, email="c@example.com"))
        await s.commit()
    env = EventEnvelope(type=APPLICATION_CREATED, data=_data(cid))

    with pytest.raises(ConnectionError):
        await consumers.handle_event(env)  # consumer will retry this
    assert (await _only(factory)).email_status == "pending"

    await consumers.handle_event(env)
    row = await _only(factory)
    assert row.email_status == "sent"
    assert len(fake.sent) == 1


async def test_candidate_email_updates_contact(factory, email) -> None:
    cid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={"id": str(cid), "email": "new@example.com", "full_name": "C"},
        )
    )
    await consumers.handle_event(EventEnvelope(type=APPLICATION_CREATED, data=_data(cid)))
    assert email.sent[0][0] == "new@example.com"


async def test_no_address_keeps_notification_in_app(factory, email) -> None:
    await consumers.handle_event(
        EventEnvelope(type=APPLICATION_CREATED, data=_data(uuid.uuid4()))
    )
    row = await _only(factory)
    assert row.email_status == "no_address"
    assert email.sent == []
