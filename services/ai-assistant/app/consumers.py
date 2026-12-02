"""Kafka consumer that keeps the assistant's read-models current.

Runs as a background task inside the service via ``run_consumer`` (retries +
dead-letter topic). Handlers are idempotent upserts/deletes keyed by id, so a
redelivered event is harmless.

Optional payload fields (``description``, ``recruiter_id``, ``resume_text``) are
only overwritten when the event actually carries them, so an older producer that
omits a field never wipes a value a newer one set.
"""

import uuid

from smarthire_common.events import (
    APPLICATION_SCORED,
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_CANDIDATE,
    TOPIC_JOB,
    TOPIC_SCORING,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger

from app.database import SessionFactory
from app.models import CandidateDoc, JobDoc, ScoreDoc

logger = get_logger(__name__)

CONSUMER_GROUP = "ai-assistant"
RESUME_TEXT_MAX_CHARS = 20_000


def _uuid(value) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _list(value) -> list[str]:
    return [str(v) for v in (value or [])]


def _apply_job(job: JobDoc, data: dict) -> None:
    job.status = str(data.get("status") or job.status or "draft")
    job.title = str(data.get("title") or job.title or "")
    job.required_skills = _list(data.get("required_skills"))
    job.mandatory_skills = _list(data.get("mandatory_skills"))
    job.extracted_keywords = _list(data.get("extracted_keywords"))
    job.hiring_stages = _list(data.get("hiring_stages"))
    job.min_experience_years = data.get("min_experience_years")
    if "description" in data:
        job.description = data.get("description")
    if "recruiter_id" in data:
        job.recruiter_id = _uuid(data.get("recruiter_id"))


def _apply_candidate(cand: CandidateDoc, data: dict) -> None:
    cand.email = data.get("email", cand.email)
    cand.full_name = data.get("full_name", cand.full_name)
    cand.headline = data.get("headline")
    cand.bio = data.get("bio")
    cand.skills = _list(data.get("skills"))
    cand.experience_years = data.get("experience_years")
    if "resume_text" in data:
        text = data.get("resume_text")
        cand.resume_text = text[:RESUME_TEXT_MAX_CHARS] if text else None


async def handle_event(env: EventEnvelope, session_factory=None) -> None:
    factory = session_factory or SessionFactory
    data = env.data
    async with factory() as session:
        if env.type == JOB_UPSERTED:
            jid = _uuid(data["id"])
            job = await session.get(JobDoc, jid)
            if job is None:
                job = JobDoc(id=jid)
                session.add(job)
            _apply_job(job, data)
            await session.commit()

        elif env.type == JOB_DELETED:
            job = await session.get(JobDoc, _uuid(data["id"]))
            if job is not None:
                await session.delete(job)
                await session.commit()

        elif env.type == CANDIDATE_UPSERTED:
            cid = _uuid(data["id"])
            cand = await session.get(CandidateDoc, cid)
            if cand is None:
                cand = CandidateDoc(id=cid)
                session.add(cand)
            _apply_candidate(cand, data)
            await session.commit()

        elif env.type == CANDIDATE_DELETED:
            cand = await session.get(CandidateDoc, _uuid(data["id"]))
            if cand is not None:
                await session.delete(cand)
                await session.commit()

        elif env.type == APPLICATION_SCORED:
            aid = _uuid(data["application_id"])
            score = await session.get(ScoreDoc, aid)
            if score is None:
                score = ScoreDoc(application_id=aid)
                session.add(score)
            score.job_id = _uuid(data["job_id"])
            score.candidate_id = _uuid(data["candidate_id"])
            score.score = float(data.get("score") or 0.0)
            score.matched_skills = _list(data.get("matched_skills"))
            await session.commit()


async def run_assistant_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_JOB, TOPIC_CANDIDATE, TOPIC_SCORING],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
