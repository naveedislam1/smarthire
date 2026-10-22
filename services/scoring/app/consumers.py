"""Kafka consumer that maintains read-models and computes application scores.

Runs as a background task inside the scoring service. Handlers are idempotent
(upsert/delete by id), so redelivered events are safe:

* ``candidate.upserted`` / ``candidate.deleted`` keep ``CandidateRef`` current.
* ``job.upserted`` / ``job.deleted`` keep ``JobRef`` current.
* ``application.created`` computes a skills-match score, upserts an
  ``ApplicationScore`` row, and stages an ``application.scored`` event on the
  **same** session (published later by the outbox relay).
"""

import uuid

from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_SCORED,
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_APPLICATION,
    TOPIC_CANDIDATE,
    TOPIC_JOB,
    TOPIC_SCORING,
    EventEnvelope,
    run_consumer,
    stage_and_commit,
)
from smarthire_common.logging import get_logger

from app.database import SessionFactory
from app.models import ApplicationScore, CandidateRef, JobRef

logger = get_logger(__name__)

CONSUMER_GROUP = "scoring"


def _match(cand_skills: list[str], job_skills: list[str]) -> tuple[list[str], float]:
    """Case-insensitive skills match → (matched_skills, score rounded to 4dp)."""
    cand_lower = {s.lower() for s in cand_skills}
    job_lower = {s.lower() for s in job_skills}
    matched = sorted(cand_lower & job_lower)
    score = round(len(matched) / max(1, len(job_skills)), 4)
    return matched, score


async def handle_event(env: EventEnvelope) -> None:
    async with SessionFactory() as session:
        if env.type == CANDIDATE_UPSERTED:
            cid = uuid.UUID(env.data["id"])
            skills = env.data.get("skills", []) or []
            ref = await session.get(CandidateRef, cid)
            if ref is None:
                session.add(CandidateRef(id=cid, skills=skills))
            else:
                ref.skills = skills
            await session.commit()

        elif env.type == CANDIDATE_DELETED:
            ref = await session.get(CandidateRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()

        elif env.type == JOB_UPSERTED:
            jid = uuid.UUID(env.data["id"])
            required = env.data.get("required_skills", []) or []
            ref = await session.get(JobRef, jid)
            if ref is None:
                session.add(JobRef(id=jid, required_skills=required))
            else:
                ref.required_skills = required
            await session.commit()

        elif env.type == JOB_DELETED:
            ref = await session.get(JobRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()

        elif env.type == APPLICATION_CREATED:
            await _handle_application_created(session, env)


async def _handle_application_created(session, env: EventEnvelope) -> None:
    application_id = uuid.UUID(env.data["id"])
    job_id = uuid.UUID(env.data["job_id"])
    candidate_id = uuid.UUID(env.data["candidate_id"])

    # Read-models may be missing (event ordering) → treat skills as empty.
    cand = await session.get(CandidateRef, candidate_id)
    job = await session.get(JobRef, job_id)
    cand_skills = list(cand.skills) if cand else []
    job_skills = list(job.required_skills) if job else []
    matched, score = _match(cand_skills, job_skills)

    # Idempotent: re-handling updates the same row, never double-creates.
    existing = await session.get(ApplicationScore, application_id)
    if existing is None:
        session.add(
            ApplicationScore(
                application_id=application_id,
                job_id=job_id,
                candidate_id=candidate_id,
                score=score,
                matched_skills=matched,
            )
        )
    else:
        existing.job_id = job_id
        existing.candidate_id = candidate_id
        existing.score = score
        existing.matched_skills = matched

    # Stage application.scored on the SAME session; a single commit persists both
    # the score row and the outbox row (the relay publishes it afterwards).
    await stage_and_commit(
        session,
        TOPIC_SCORING,
        EventEnvelope(
            type=APPLICATION_SCORED,
            data={
                "application_id": str(application_id),
                "job_id": str(job_id),
                "candidate_id": str(candidate_id),
                "score": score,
                "matched_skills": matched,
            },
        ),
    )


async def run_scoring_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_CANDIDATE, TOPIC_JOB, TOPIC_APPLICATION],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
