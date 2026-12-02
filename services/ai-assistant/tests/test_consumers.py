"""The read-model consumer keeps job / candidate / score docs current, idempotently."""

import uuid

from app.consumers import handle_event
from app.models import CandidateDoc, JobDoc, ScoreDoc
from smarthire_common.events import (
    APPLICATION_SCORED,
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    EventEnvelope,
)


async def test_job_upserted_and_deleted(factory) -> None:
    jid = uuid.uuid4()
    rid = uuid.uuid4()
    env = EventEnvelope(type=JOB_UPSERTED, data={
        "id": str(jid), "status": "ready", "title": "Data Engineer",
        "required_skills": ["SQL"], "extracted_keywords": ["etl"], "hiring_stages": [],
        "min_experience_years": 3, "mandatory_skills": ["SQL"],
        "description": "Pipelines.", "recruiter_id": str(rid),
    })
    await handle_event(env, factory)
    await handle_event(env, factory)  # redelivery is harmless
    # An older producer without description/recruiter_id must not wipe them.
    await handle_event(EventEnvelope(type=JOB_UPSERTED, data={
        "id": str(jid), "status": "ready", "title": "Data Engineer II",
        "required_skills": ["SQL", "Python"],
    }), factory)
    async with factory() as s:
        job = await s.get(JobDoc, jid)
    assert job.title == "Data Engineer II"
    assert job.required_skills == ["SQL", "Python"]
    assert job.description == "Pipelines." and job.recruiter_id == rid

    await handle_event(EventEnvelope(type=JOB_DELETED, data={"id": str(jid)}), factory)
    async with factory() as s:
        assert await s.get(JobDoc, jid) is None


async def test_candidate_upserted_with_optional_resume_text(factory) -> None:
    cid = uuid.uuid4()
    await handle_event(EventEnvelope(type=CANDIDATE_UPSERTED, data={
        "id": str(cid), "email": "a@b.c", "full_name": "A B", "skills": ["Go"],
        "experience_years": 4, "headline": "Gopher", "bio": None,
        "resume_text": "x" * 30_000,
    }), factory)
    async with factory() as s:
        cand = await s.get(CandidateDoc, cid)
    assert cand.full_name == "A B" and cand.skills == ["Go"]
    assert len(cand.resume_text) == 20_000  # truncated

    # Event without resume_text keeps the stored text.
    await handle_event(EventEnvelope(type=CANDIDATE_UPSERTED, data={
        "id": str(cid), "skills": ["Go", "Rust"], "headline": "Gopher"}), factory)
    async with factory() as s:
        cand = await s.get(CandidateDoc, cid)
    assert cand.skills == ["Go", "Rust"] and len(cand.resume_text) == 20_000

    await handle_event(EventEnvelope(type=CANDIDATE_DELETED, data={"id": str(cid)}), factory)
    async with factory() as s:
        assert await s.get(CandidateDoc, cid) is None


async def test_application_scored(factory) -> None:
    aid, jid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    data = {"application_id": str(aid), "job_id": str(jid), "candidate_id": str(cid),
            "score": 0.5, "matched_skills": ["sql"]}
    await handle_event(EventEnvelope(type=APPLICATION_SCORED, data=data), factory)
    await handle_event(EventEnvelope(type=APPLICATION_SCORED, data={**data, "score": 0.75}),
                       factory)
    async with factory() as s:
        score = await s.get(ScoreDoc, aid)
    assert score.score == 0.75 and score.job_id == jid
