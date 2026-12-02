"""Kafka consumer that maintains the job/candidate read-models.

Runs as a background task inside the applications service. Handlers are
idempotent (upsert/delete by id), so redelivered events are safe.
"""

import uuid

from smarthire_common.enums import PIPELINE_STAGES
from smarthire_common.events import (
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_CANDIDATE,
    TOPIC_JOB,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger

from app.database import SessionFactory
from app.models import CandidateRef, JobRef

logger = get_logger(__name__)

CONSUMER_GROUP = "applications-read-models"


async def handle_event(env: EventEnvelope) -> None:
    async with SessionFactory() as session:
        if env.type == JOB_UPSERTED:
            data = env.data
            job_id = uuid.UUID(data["id"])
            ref = await session.get(JobRef, job_id)
            if ref is None:
                ref = JobRef(id=job_id)
                session.add(ref)
            ref.status = data["status"]
            ref.title = data.get("title")
            if data.get("recruiter_id"):
                ref.recruiter_id = uuid.UUID(data["recruiter_id"])
            # Older events lack these fields: keep what we have / the defaults.
            if "hiring_stages" in data:
                ref.hiring_stages = list(data["hiring_stages"] or [])
            elif ref.hiring_stages is None:
                ref.hiring_stages = list(PIPELINE_STAGES)
            ref.min_experience_years = data.get("min_experience_years")
            ref.mandatory_skills = list(data.get("mandatory_skills") or [])
            await session.commit()

        elif env.type == JOB_DELETED:
            ref = await session.get(JobRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()

        elif env.type == CANDIDATE_UPSERTED:
            cid = uuid.UUID(env.data["id"])
            ref = await session.get(CandidateRef, cid)
            if ref is None:
                ref = CandidateRef(id=cid)
                session.add(ref)
            ref.skills = list(env.data.get("skills") or [])
            ref.experience_years = env.data.get("experience_years")
            await session.commit()

        elif env.type == CANDIDATE_DELETED:
            ref = await session.get(CandidateRef, uuid.UUID(env.data["id"]))
            if ref is not None:
                await session.delete(ref)
                await session.commit()


async def run_read_model_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_JOB, TOPIC_CANDIDATE],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
