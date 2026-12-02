"""Kafka consumer that maintains read-models and computes application scores.

Runs as a background task inside the scoring service. Handlers are idempotent
(upsert/delete by id), so redelivered events are safe:

* ``candidate.upserted`` / ``candidate.deleted`` keep ``CandidateRef`` current.
* ``job.upserted`` / ``job.deleted`` keep ``JobRef`` current.
* ``application.created`` computes a skills-match score, upserts an
  ``ApplicationScore`` row, and stages an ``application.scored`` event on the
  **same** session (published later by the outbox relay).
* When a candidate's skills or a job's required skills change, every existing
  score for that candidate / job is recomputed (and re-announced), so scores
  never go stale.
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
    stage_event,
)
from smarthire_common.logging import get_logger
from sqlalchemy import select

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


def _job_skills(data: dict) -> list[str]:
    """Required skills, or the keywords the publishing workflow extracted when the
    recruiter listed none."""
    return list(data.get("required_skills") or data.get("extracted_keywords") or [])


async def handle_event(env: EventEnvelope) -> None:
    async with SessionFactory() as session:
        if env.type == CANDIDATE_UPSERTED:
            cid = uuid.UUID(env.data["id"])
            skills = env.data.get("skills", []) or []
            ref = await session.get(CandidateRef, cid)
            changed = ref is not None and list(ref.skills) != list(skills)
            if ref is None:
                session.add(CandidateRef(id=cid, skills=skills))
            else:
                ref.skills = skills
            if changed:
                await _rescore(session, ApplicationScore.candidate_id == cid)
            await session.commit()

        elif env.type == CANDIDATE_DELETED:
            ref = await session.get(CandidateRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()

        elif env.type == JOB_UPSERTED:
            jid = uuid.UUID(env.data["id"])
            required = _job_skills(env.data)
            recruiter = env.data.get("recruiter_id")
            ref = await session.get(JobRef, jid)
            changed = ref is not None and list(ref.required_skills) != required
            if ref is None:
                ref = JobRef(id=jid, required_skills=required)
                session.add(ref)
            else:
                ref.required_skills = required
            if recruiter:
                ref.recruiter_id = uuid.UUID(recruiter)
            if changed:
                await _rescore(session, ApplicationScore.job_id == jid)
            await session.commit()

        elif env.type == JOB_DELETED:
            ref = await session.get(JobRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()

        elif env.type == APPLICATION_CREATED:
            await _handle_application_created(session, env)


async def _compute(session, job_id: uuid.UUID, candidate_id: uuid.UUID):
    # Read-models may be missing (event ordering) → treat skills as empty.
    cand = await session.get(CandidateRef, candidate_id)
    job = await session.get(JobRef, job_id)
    cand_skills = list(cand.skills) if cand else []
    job_skills = list(job.required_skills) if job else []
    return _match(cand_skills, job_skills)


async def _stage_scored(session, score: ApplicationScore, *, rescored: bool = False) -> None:
    await stage_event(
        session,
        TOPIC_SCORING,
        EventEnvelope(
            type=APPLICATION_SCORED,
            data={
                "application_id": str(score.application_id),
                "job_id": str(score.job_id),
                "candidate_id": str(score.candidate_id),
                "score": score.score,
                "matched_skills": list(score.matched_skills),
                "rescored": rescored,
            },
        ),
    )


async def _rescore(session, condition) -> None:
    """Recompute every score matching ``condition``; staged, not committed (the
    caller commits it with the read-model change)."""
    await session.flush()  # make the new skills visible to _compute
    scores = (await session.scalars(select(ApplicationScore).where(condition))).all()
    for row in scores:
        matched, value = await _compute(session, row.job_id, row.candidate_id)
        if value == row.score and matched == list(row.matched_skills):
            continue
        row.score, row.matched_skills = value, matched
        await _stage_scored(session, row, rescored=True)
    if scores:
        logger.info("Rescored %d application(s)", len(scores))


async def _handle_application_created(session, env: EventEnvelope) -> None:
    application_id = uuid.UUID(env.data["id"])
    job_id = uuid.UUID(env.data["job_id"])
    candidate_id = uuid.UUID(env.data["candidate_id"])
    matched, score = await _compute(session, job_id, candidate_id)

    # Idempotent: re-handling updates the same row, never double-creates.
    row = await session.get(ApplicationScore, application_id)
    if row is None:
        row = ApplicationScore(
            application_id=application_id,
            job_id=job_id,
            candidate_id=candidate_id,
            score=score,
            matched_skills=matched,
        )
        session.add(row)
    else:
        row.job_id = job_id
        row.candidate_id = candidate_id
        row.score = score
        row.matched_skills = matched

    # Stage application.scored on the SAME session; a single commit persists both
    # the score row and the outbox row (the relay publishes it afterwards).
    await _stage_scored(session, row)
    await session.commit()


async def run_scoring_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_CANDIDATE, TOPIC_JOB, TOPIC_APPLICATION],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
