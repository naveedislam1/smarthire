"""The scoring consumer maintains read-models and computes scores."""

import uuid

import app.consumers as consumers
import pytest
from app.database import Base
from app.models import ApplicationScore, CandidateRef, JobRef
from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_SCORED,
    CANDIDATE_UPSERTED,
    JOB_UPSERTED,
    TOPIC_SCORING,
    EventEnvelope,
    OutboxEvent,
)
from sqlalchemy import func, select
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


async def test_candidate_and_job_upserted_populate_refs(factory) -> None:
    cid = uuid.uuid4()
    jid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(type=CANDIDATE_UPSERTED, data={"id": str(cid), "skills": ["Python", "SQL"]})
    )
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={"id": str(jid), "status": "ready", "required_skills": ["python", "aws"]},
        )
    )
    async with factory() as s:
        cand = await s.get(CandidateRef, cid)
        job = await s.get(JobRef, jid)
        assert cand is not None and cand.skills == ["Python", "SQL"]
        assert job is not None and job.required_skills == ["python", "aws"]


async def test_application_created_computes_score_and_stages_event(factory) -> None:
    cid = uuid.uuid4()
    jid = uuid.uuid4()
    app_id = uuid.uuid4()
    # Candidate has python, docker, sql; job needs Python, SQL, AWS (case-insensitive).
    await consumers.handle_event(
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={"id": str(cid), "skills": ["python", "Docker", "sql"]},
        )
    )
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={"id": str(jid), "status": "ready", "required_skills": ["Python", "SQL", "AWS"]},
        )
    )
    await consumers.handle_event(
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={
                "id": str(app_id),
                "job_id": str(jid),
                "candidate_id": str(cid),
                "status": "applied",
            },
        )
    )

    async with factory() as s:
        score = await s.get(ApplicationScore, app_id)
        assert score is not None
        assert score.matched_skills == ["python", "sql"]
        assert score.score == pytest.approx(0.6667)

        # An application.scored event was staged in the outbox.
        out = (
            await s.scalars(select(OutboxEvent).where(OutboxEvent.type == APPLICATION_SCORED))
        ).all()
        assert len(out) == 1
        row = out[0]
        assert row.topic == TOPIC_SCORING
        assert row.payload["data"]["matched_skills"] == ["python", "sql"]
        assert row.payload["data"]["application_id"] == str(app_id)


async def test_application_created_missing_refs_scores_zero(factory) -> None:
    # No candidate/job read-models yet → skills treated as empty, score 0.0.
    app_id = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={
                "id": str(app_id),
                "job_id": str(uuid.uuid4()),
                "candidate_id": str(uuid.uuid4()),
                "status": "applied",
            },
        )
    )
    async with factory() as s:
        score = await s.get(ApplicationScore, app_id)
        assert score is not None
        assert score.score == 0.0
        assert score.matched_skills == []


async def test_redelivery_is_idempotent(factory) -> None:
    cid = uuid.uuid4()
    jid = uuid.uuid4()
    app_id = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(type=CANDIDATE_UPSERTED, data={"id": str(cid), "skills": ["python"]})
    )
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={"id": str(jid), "status": "ready", "required_skills": ["python"]},
        )
    )
    env = EventEnvelope(
        type=APPLICATION_CREATED,
        data={"id": str(app_id), "job_id": str(jid), "candidate_id": str(cid), "status": "applied"},
    )
    await consumers.handle_event(env)
    await consumers.handle_event(env)  # redelivery

    async with factory() as s:
        count = await s.scalar(select(func.count()).select_from(ApplicationScore))
        assert count == 1
        score = await s.get(ApplicationScore, app_id)
        assert score.score == pytest.approx(1.0)
        assert score.matched_skills == ["python"]


async def test_skill_changes_rescore_existing_applications(factory) -> None:
    cid, jid, app_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def send(event_type, **data):
        await consumers.handle_event(EventEnvelope(type=event_type, data=data))

    await send(CANDIDATE_UPSERTED, id=str(cid), skills=["python"])
    await send(JOB_UPSERTED, id=str(jid), status="ready", required_skills=["python", "kafka"])
    await send(APPLICATION_CREATED, id=str(app_id), job_id=str(jid), candidate_id=str(cid))

    async def current() -> float:
        async with factory() as s:
            return (await s.get(ApplicationScore, app_id)).score

    assert await current() == pytest.approx(0.5)
    await send(CANDIDATE_UPSERTED, id=str(cid), skills=["python", "kafka"])  # learned kafka
    assert await current() == pytest.approx(1.0)
    await send(
        JOB_UPSERTED, id=str(jid), status="ready", required_skills=["python", "kafka", "aws", "go"]
    )
    assert await current() == pytest.approx(0.5)
    # An unchanged job does not re-announce anything.
    await send(
        JOB_UPSERTED, id=str(jid), status="ready", required_skills=["python", "kafka", "aws", "go"]
    )

    async with factory() as s:
        scored = (
            await s.scalars(select(OutboxEvent).where(OutboxEvent.type == APPLICATION_SCORED))
        ).all()
        assert [e.payload["data"]["rescored"] for e in scored] == [False, True, True]


async def test_job_keywords_are_used_when_no_skills_listed(factory) -> None:
    cid, jid, app_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(type=CANDIDATE_UPSERTED, data={"id": str(cid), "skills": ["go"]})
    )
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(jid),
                "status": "ready",
                "required_skills": [],
                "extracted_keywords": ["go", "grpc"],
            },
        )
    )
    await consumers.handle_event(
        EventEnvelope(
            type=APPLICATION_CREATED,
            data={"id": str(app_id), "job_id": str(jid), "candidate_id": str(cid)},
        )
    )
    async with factory() as s:
        assert (await s.get(ApplicationScore, app_id)).score == pytest.approx(0.5)
