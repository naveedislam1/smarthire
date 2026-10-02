"""Jobs service event publisher + a helper to emit job.upserted."""

from smarthire_common.events import (
    JOB_UPSERTED,
    TOPIC_JOB,
    EventEnvelope,
    KafkaEventPublisher,
    stage_event,
)

from app.config import settings
from app.models import Job

publisher = KafkaEventPublisher(settings.kafka_bootstrap_servers)


def get_publisher() -> KafkaEventPublisher:
    return publisher


async def publish_job_upserted(pub: KafkaEventPublisher, job: Job) -> None:
    """Emit the job's id + status so consumers (applications) can track it."""
    # Expect callers to pass an async DB session as `pub` for compatibility with
    # the existing helper name. If a Kafka publisher is passed, fall back to
    # best-effort publish.
    try:
        # `pub` may be an AsyncSession in our migrated codepaths
        from sqlalchemy.ext.asyncio import AsyncSession

        if isinstance(pub, AsyncSession):
            await stage_event(
                pub,
                TOPIC_JOB,
                EventEnvelope(
                    type=JOB_UPSERTED,
                    data={"id": str(job.id), "status": job.status.value},
                ),
            )
            return
    except Exception:
        # not an AsyncSession
        pass

    # Fallback for legacy callers that pass a publisher
    await pub.publish(
        TOPIC_JOB,
        EventEnvelope(
            type=JOB_UPSERTED, data={"id": str(job.id), "status": job.status.value}
        ),
    )
