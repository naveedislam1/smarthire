"""Terminal Kafka consumer that maintains the analytics fact tables.

Runs as a background task inside the analytics service and subscribes to **all**
domain topics. Every branch is idempotent via :class:`ProcessedEvent`: before
applying anything we check whether this ``event_id`` was already processed, and
we persist the ProcessedEvent row in the *same* commit as the fact changes, so a
redelivered event never double-counts.
"""

import uuid

from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    ASSISTANT_QUERY,
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    EVENT_DEAD_LETTERED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_APPLICATION,
    TOPIC_ASSISTANT,
    TOPIC_CANDIDATE,
    TOPIC_DEAD_LETTER,
    TOPIC_JOB,
    TOPIC_SCORING,
    TOPIC_USER,
    USER_REGISTERED,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger

from app.config import settings
from app.database import SessionFactory
from app.event_store import build_event_store
from app.models import (
    ApplicationFact,
    AssistantFact,
    CandidateFact,
    JobFact,
    ProcessedEvent,
    SystemErrorFact,
    UserFact,
)

logger = get_logger(__name__)

CONSUMER_GROUP = "analytics"
# Terminal consumer — projects from every domain topic.
ANALYTICS_TOPICS = [
    TOPIC_CANDIDATE,
    TOPIC_JOB,
    TOPIC_APPLICATION,
    TOPIC_SCORING,
    TOPIC_USER,
    TOPIC_DEAD_LETTER,  # failed background tasks → "system errors"
    TOPIC_ASSISTANT,  # Part B: AI assistant usage
]

_INTERVIEW_STATUSES = {"interview", "offer", "hired"}

# Every event is also kept, as received, in the raw event store (MongoDB).
event_store = build_event_store(settings.mongo_url)


def _uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def handle_event(env: EventEnvelope) -> None:
    """Store the raw event, then apply it to the fact tables — both idempotently."""
    await event_store.append(env)
    async with SessionFactory() as session:
        # Idempotency gate: already applied? do nothing.
        if await session.get(ProcessedEvent, env.event_id) is not None:
            return

        data = env.data
        etype = env.type

        if etype == USER_REGISTERED:
            uid = _uuid(data["id"])
            if await session.get(UserFact, uid) is None:
                session.add(UserFact(id=uid, role=data["role"]))

        elif etype == CANDIDATE_UPSERTED:
            cid = _uuid(data["id"])
            if await session.get(CandidateFact, cid) is None:
                session.add(CandidateFact(id=cid))

        elif etype == CANDIDATE_DELETED:
            cf = await session.get(CandidateFact, _uuid(data["id"]))
            if cf is not None:
                await session.delete(cf)

        elif etype == JOB_UPSERTED:
            jid = _uuid(data["id"])
            jf = await session.get(JobFact, jid)
            if jf is None:
                session.add(JobFact(id=jid, status=data["status"]))
            else:
                jf.status = data["status"]

        elif etype == JOB_DELETED:
            jf = await session.get(JobFact, _uuid(data["id"]))
            if jf is not None:
                await session.delete(jf)

        elif etype == APPLICATION_CREATED:
            aid = _uuid(data["id"])
            if await session.get(ApplicationFact, aid) is None:
                session.add(
                    ApplicationFact(
                        id=aid,
                        job_id=_uuid(data["job_id"]),
                        candidate_id=_uuid(data["candidate_id"]),
                        status=data["status"],
                        created_at=env.occurred_at,
                    )
                )

        elif etype == APPLICATION_STAGE_CHANGED:
            af = await session.get(ApplicationFact, _uuid(data["id"]))
            if af is not None:
                new_status = data["status"]
                af.status = new_status
                if new_status in _INTERVIEW_STATUSES:
                    af.reached_interview = True
                if new_status == "hired":
                    af.hired_at = env.occurred_at

        elif etype == APPLICATION_WITHDRAWN:
            af = await session.get(ApplicationFact, _uuid(data["id"]))
            if af is not None:
                af.status = "withdrawn"

        elif etype == ASSISTANT_QUERY:
            fid = _uuid(data["id"])
            if await session.get(AssistantFact, fid) is None:
                session.add(
                    AssistantFact(
                        id=fid,
                        kind=str(data["kind"]),
                        role=str(data["role"]),
                        user_id=_uuid(data["user_id"]),
                        status=str(data.get("status") or "succeeded"),
                        input_tokens=int(data.get("input_tokens") or 0),
                        output_tokens=int(data.get("output_tokens") or 0),
                        latency_ms=int(data.get("latency_ms") or 0),
                        occurred_at=env.occurred_at,
                    )
                )

        elif etype == EVENT_DEAD_LETTERED:
            session.add(
                SystemErrorFact(
                    id=env.event_id,
                    original_topic=str(data.get("original_topic", "")),
                    consumer_group=str(data.get("consumer_group", "")),
                    error=str(data.get("error", ""))[:2000],
                    occurred_at=env.occurred_at,
                )
            )

        # application.scored (and any unknown type) carries no fact change, but we
        # still record it as processed so redelivery is a no-op.

        session.add(ProcessedEvent(event_id=env.event_id))
        await session.commit()


async def run_analytics_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=ANALYTICS_TOPICS,
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
