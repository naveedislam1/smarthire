"""Jobs service event publisher + a helper to emit job.upserted."""

from smarthire_common.events import (
    JOB_UPSERTED,
    TOPIC_JOB,
    EventEnvelope,
    KafkaEventPublisher,
    stage_and_commit,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Job

publisher = KafkaEventPublisher(settings.kafka_bootstrap_servers)


def get_publisher() -> KafkaEventPublisher:
    return publisher


def _job_payload(job: Job) -> dict:
    """Carry enough job state for downstream read-models (applications,
    scoring, search) to act without calling back into this service."""
    return {
        "id": str(job.id),
        "status": job.status.value,
        "title": job.title,
        "required_skills": list(job.required_skills or []),
        "extracted_keywords": list(job.extracted_keywords or []),
        "hiring_stages": list(job.hiring_stages or []),
        "min_experience_years": job.min_experience_years,
        "mandatory_skills": list(job.mandatory_skills or []),
        "recruiter_id": str(job.recruiter_id) if job.recruiter_id else None,
        "location": job.location,
        "employment_type": job.employment_type.value if job.employment_type else None,
        # Part B (ai-assistant): JD text for JD optimization.
        "description": job.description,
    }


async def publish_job_upserted(pub: KafkaEventPublisher | AsyncSession, job: Job) -> None:
    """Emit job.upserted. When given a DB session, stage it in the outbox and
    commit — together with the job change, which must not be committed yet."""
    envelope = EventEnvelope(type=JOB_UPSERTED, data=_job_payload(job))
    if isinstance(pub, AsyncSession):
        await stage_and_commit(pub, TOPIC_JOB, envelope)
        return
    await pub.publish(TOPIC_JOB, envelope)
