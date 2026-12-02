"""Event contracts + Kafka producer/consumer shared across services.

Topics are one-per-domain; the specific event is named by ``EventEnvelope.type``
(e.g. ``job.upserted``). Consumers dedupe/act idempotently, and both producer and
consumer are **fail-soft** — a Kafka outage degrades eventing, it never crashes
the owning service (fault isolation).
"""

import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field

# --- Topics (one per producing domain) ---
TOPIC_CANDIDATE = "candidate-events"
TOPIC_JOB = "job-events"
TOPIC_APPLICATION = "application-events"
TOPIC_SCORING = "scoring-events"
TOPIC_USER = "user-events"

# --- Event type names ---
# candidate.upserted carries {id, skills, headline, bio}; candidate.deleted {id}
CANDIDATE_UPSERTED = "candidate.upserted"
CANDIDATE_DELETED = "candidate.deleted"
# job.upserted carries {id, status, title, required_skills, extracted_keywords}
JOB_UPSERTED = "job.upserted"
JOB_DELETED = "job.deleted"
APPLICATION_CREATED = "application.created"
APPLICATION_STAGE_CHANGED = "application.stage_changed"
APPLICATION_WITHDRAWN = "application.withdrawn"
# application.scored carries {application_id, job_id, candidate_id, score, matched_skills}
APPLICATION_SCORED = "application.scored"
# user.registered carries {id, role}
USER_REGISTERED = "user.registered"


class EventEnvelope(BaseModel):
    """Common wrapper for every domain event.

    ``event_id`` enables idempotent consumers; ``type`` names the event; ``data``
    carries the domain payload.
    """

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    type: str
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: dict


from smarthire_common.events.consumer import run_consumer  # noqa: E402
from smarthire_common.events.outbox import (  # noqa: E402
    OutboxEvent,
    run_outbox_relay,
    stage_and_commit,
    stage_event,
)
from smarthire_common.events.producer import KafkaEventPublisher  # noqa: E402

__all__ = [
    "EventEnvelope",
    "KafkaEventPublisher",
    "run_consumer",
    "TOPIC_CANDIDATE",
    "TOPIC_JOB",
    "TOPIC_APPLICATION",
    "TOPIC_SCORING",
    "TOPIC_USER",
    "CANDIDATE_UPSERTED",
    "CANDIDATE_DELETED",
    "JOB_UPSERTED",
    "JOB_DELETED",
    "APPLICATION_CREATED",
    "APPLICATION_STAGE_CHANGED",
    "APPLICATION_WITHDRAWN",
    "APPLICATION_SCORED",
    "USER_REGISTERED",
    "OutboxEvent",
    "stage_event",
    "stage_and_commit",
    "run_outbox_relay",
]
