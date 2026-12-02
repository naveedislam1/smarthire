"""The terminal consumer projects events into facts; metrics() reads them back.

Feeds a realistic cross-domain event sequence through ``handle_event`` and then
asserts the computed Part A metrics. Also proves idempotency: replaying an event
with the same ``event_id`` does not double-count.
"""

import uuid
from datetime import UTC, datetime

import app.consumers as consumers
import pytest
from app.database import Base
from app.repository import AnalyticsRepository
from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_STAGE_CHANGED,
    CANDIDATE_UPSERTED,
    JOB_UPSERTED,
    USER_REGISTERED,
    EventEnvelope,
)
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


# Fixed ids so assertions are deterministic.
JOB1 = uuid.uuid4()
JOB2 = uuid.uuid4()
CAND_A = uuid.uuid4()
CAND_B = uuid.uuid4()
APP1 = uuid.uuid4()
APP2 = uuid.uuid4()
APP3 = uuid.uuid4()

DAY1 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
DAY2 = datetime(2026, 1, 2, 10, 0, 0, tzinfo=UTC)
HIRED = datetime(2026, 1, 3, 10, 0, 0, tzinfo=UTC)  # 2 days after DAY1


async def _seed(factory) -> None:
    events = [
        # two users, two roles
        EventEnvelope(
            type=USER_REGISTERED, data={"id": str(uuid.uuid4()), "role": "recruiter"}
        ),
        EventEnvelope(
            type=USER_REGISTERED, data={"id": str(uuid.uuid4()), "role": "candidate"}
        ),
        # two candidates
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={"id": str(CAND_A), "skills": [], "headline": None, "bio": None},
        ),
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={"id": str(CAND_B), "skills": [], "headline": None, "bio": None},
        ),
        # one published (ready) job, one failed workflow
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(JOB1),
                "status": "ready",
                "title": "Engineer",
                "required_skills": [],
                "extracted_keywords": [],
            },
        ),
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(JOB2),
                "status": "failed",
                "title": "Broken",
                "required_skills": [],
                "extracted_keywords": [],
            },
        ),
        # applications: JOB1 gets two, JOB2 gets one
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={
                "id": str(APP1),
                "job_id": str(JOB1),
                "candidate_id": str(CAND_A),
                "status": "applied",
            },
            occurred_at=DAY1,
        ),
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={
                "id": str(APP2),
                "job_id": str(JOB1),
                "candidate_id": str(CAND_B),
                "status": "applied",
            },
            occurred_at=DAY1,
        ),
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={
                "id": str(APP3),
                "job_id": str(JOB2),
                "candidate_id": str(CAND_A),
                "status": "applied",
            },
            occurred_at=DAY2,
        ),
        # APP1 reaches interview; APP2 gets hired
        EventEnvelope(
            type=APPLICATION_STAGE_CHANGED,
            data={
                "id": str(APP1),
                "job_id": str(JOB1),
                "candidate_id": str(CAND_A),
                "status": "interview",
            },
        ),
        EventEnvelope(
            type=APPLICATION_STAGE_CHANGED,
            data={
                "id": str(APP2),
                "job_id": str(JOB1),
                "candidate_id": str(CAND_B),
                "status": "hired",
            },
            occurred_at=HIRED,
        ),
    ]
    for env in events:
        await consumers.handle_event(env)


async def test_metrics_from_event_stream(factory) -> None:
    await _seed(factory)

    async with factory() as session:
        metrics = await AnalyticsRepository(session).metrics()

    assert metrics["total_candidates"] == 2
    assert metrics["total_recruiters"] == 1
    assert metrics["total_jobs_published"] == 1
    assert metrics["failed_workflows"] == 1

    assert metrics["new_applications_over_time"] == [
        {"date": "2026-01-01", "count": 2},
        {"date": "2026-01-02", "count": 1},
    ]

    # 2 of 3 applications reached interview (APP1 interview, APP2 hired)
    assert metrics["application_to_interview_rate"] == pytest.approx(2 / 3)

    # Only APP2 hired: DAY1 -> HIRED is exactly 2 days.
    assert metrics["average_time_to_hire_seconds"] == pytest.approx(2 * 24 * 3600)

    assert metrics["most_applied_jobs"] == [
        {"job_id": str(JOB1), "count": 2},
        {"job_id": str(JOB2), "count": 1},
    ]

    # 3 applications across 2 distinct candidates
    assert metrics["average_applications_per_candidate"] == pytest.approx(1.5)


async def test_idempotent_replay_does_not_double_count(factory) -> None:
    env = EventEnvelope(
        type=CANDIDATE_UPSERTED,
        data={"id": str(CAND_A), "skills": [], "headline": None, "bio": None},
    )
    await consumers.handle_event(env)
    # Replay the SAME event_id — must be a no-op.
    await consumers.handle_event(env)

    app_env = EventEnvelope(
        type=APPLICATION_CREATED,
        data={
            "id": str(APP1),
            "job_id": str(JOB1),
            "candidate_id": str(CAND_A),
            "status": "applied",
        },
        occurred_at=DAY1,
    )
    await consumers.handle_event(app_env)
    await consumers.handle_event(app_env)  # replay

    async with factory() as session:
        metrics = await AnalyticsRepository(session).metrics()

    assert metrics["total_candidates"] == 1
    assert metrics["average_applications_per_candidate"] == pytest.approx(1.0)
    assert metrics["most_applied_jobs"] == [{"job_id": str(JOB1), "count": 1}]


async def test_dead_lettered_events_count_as_system_errors(factory) -> None:
    from smarthire_common.events import EVENT_DEAD_LETTERED

    def dead(group: str) -> EventEnvelope:
        return EventEnvelope(
            type=EVENT_DEAD_LETTERED,
            data={
                "original_topic": "application-events",
                "consumer_group": group,
                "error": "RuntimeError: boom",
                "attempts": 4,
                "original_event": {},
            },
        )

    first = dead("notifications")
    for env in (first, first, dead("notifications"), dead("scoring")):  # one redelivery
        await consumers.handle_event(env)

    async with factory() as session:
        metrics = await AnalyticsRepository(session).metrics()
    assert metrics["system_errors"] == 3
    assert metrics["system_errors_by_consumer"] == {"notifications": 2, "scoring": 1}
