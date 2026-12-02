"""Part B metric: AI Assistant Usage from assistant.query events (idempotent)."""

import uuid

import app.consumers as consumers
import pytest
from app.database import Base
from app.repository import AnalyticsRepository
from httpx import AsyncClient
from smarthire_common.events import ASSISTANT_QUERY, EventEnvelope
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


def _query(kind: str, role: str, status: str = "succeeded") -> EventEnvelope:
    return EventEnvelope(
        type=ASSISTANT_QUERY,
        data={
            "id": str(uuid.uuid4()), "kind": kind, "role": role,
            "user_id": str(uuid.uuid4()), "job_id": None, "candidate_id": None,
            "input_tokens": 120, "output_tokens": 40, "latency_ms": 900, "status": status,
        },
    )


async def test_assistant_usage_metric(factory) -> None:
    summary = _query("resume_summary", "recruiter")
    events = [
        summary,
        summary,  # redelivered → counted once
        _query("resume_summary", "recruiter", status="failed"),
        _query("shortlist", "recruiter"),
        _query("candidate_fit", "candidate"),
        _query("explain_requirement", "candidate"),
    ]
    for env in events:
        await consumers.handle_event(env)

    async with factory() as s:
        usage = (await AnalyticsRepository(s).metrics())["ai_assistant_usage"]
    assert usage == {
        "recruiter_queries": 3,
        "candidate_queries": 2,
        "summaries_generated": 1,
        "by_kind": {
            "candidate_fit": 1,
            "explain_requirement": 1,
            "resume_summary": 2,
            "shortlist": 1,
        },
    }


async def test_metrics_api_exposes_assistant_usage(client: AsyncClient, recruiter_headers) -> None:
    resp = await client.get("/api/v1/analytics/metrics", headers=recruiter_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["ai_assistant_usage"] == {
        "recruiter_queries": 0,
        "candidate_queries": 0,
        "summaries_generated": 0,
        "by_kind": {},
    }
