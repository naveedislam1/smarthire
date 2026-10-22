"""The consumer records a notification per application lifecycle event."""

import uuid

import app.consumers as consumers
import pytest
from app.database import Base
from app.models import Notification
from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    EventEnvelope,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
async def factory(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(consumers, "SessionFactory", f)
    yield f
    await engine.dispose()


def _data(candidate_id: uuid.UUID, status: str = "submitted") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
        "candidate_id": str(candidate_id),
        "status": status,
    }


async def _only(factory) -> Notification:
    async with factory() as s:
        rows = list((await s.scalars(select(Notification))).all())
    assert len(rows) == 1
    return rows[0]


async def test_application_created(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid)
    await consumers.handle_event(EventEnvelope(type=APPLICATION_CREATED, data=data))

    row = await _only(factory)
    assert row.type == "application_received"
    assert row.candidate_id == cid
    assert row.message == f"Application received for job {data['job_id']}."


async def test_application_stage_changed(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid, status="interview")
    await consumers.handle_event(
        EventEnvelope(type=APPLICATION_STAGE_CHANGED, data=data)
    )

    row = await _only(factory)
    assert row.type == "stage_changed"
    assert row.candidate_id == cid
    assert row.message == f"Your application {data['id']} moved to interview."


async def test_application_withdrawn(factory) -> None:
    cid = uuid.uuid4()
    data = _data(cid)
    await consumers.handle_event(EventEnvelope(type=APPLICATION_WITHDRAWN, data=data))

    row = await _only(factory)
    assert row.type == "withdrawn"
    assert row.candidate_id == cid
    assert row.message == f"Your application {data['id']} was withdrawn."


async def test_unknown_event_ignored(factory) -> None:
    await consumers.handle_event(
        EventEnvelope(type="application.something_else", data=_data(uuid.uuid4()))
    )
    async with factory() as s:
        assert list((await s.scalars(select(Notification))).all()) == []
