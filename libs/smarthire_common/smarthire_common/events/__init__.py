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
# AI assistant usage (Part B): one event per assistant query/summary.
TOPIC_ASSISTANT = "assistant-events"
# Events a consumer could not handle after retries land here (see consumer.py).
TOPIC_DEAD_LETTER = "dead-letter-events"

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
# application.interview_* carry the application fields plus {application_id,
# interview_id, round, scheduled_at, interview_status}
# Every type's full contract is in events/schemas.py (enforced on publish).
APPLICATION_INTERVIEW_SCHEDULED = "application.interview_scheduled"
APPLICATION_INTERVIEW_UPDATED = "application.interview_updated"
# application.scored carries {application_id, job_id, candidate_id, score, matched_skills}
APPLICATION_SCORED = "application.scored"
# user.registered carries {id, role, email, full_name}
USER_REGISTERED = "user.registered"
# system.dead_lettered carries {original_topic, consumer_group, error, attempts,
# original_event (the event as a dict, or the raw text when it was unreadable)}
EVENT_DEAD_LETTERED = "system.dead_lettered"
# assistant.query carries {id, kind, role, user_id, job_id, candidate_id,
# input_tokens, output_tokens, latency_ms, status}
ASSISTANT_QUERY = "assistant.query"


class EventEnvelope(BaseModel):
    """Common wrapper for every domain event.

    ``event_id`` enables idempotent consumers; ``type`` names the event; ``data``
    carries the domain payload. ``trace`` carries the W3C trace context of the
    request that produced the event, so a consumer's span joins the same trace
    even though the outbox relay publishes it later.
    """

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    type: str
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: dict
    trace: dict[str, str] = Field(default_factory=dict)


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
    "TOPIC_DEAD_LETTER",
    "CANDIDATE_UPSERTED",
    "CANDIDATE_DELETED",
    "JOB_UPSERTED",
    "JOB_DELETED",
    "APPLICATION_CREATED",
    "APPLICATION_STAGE_CHANGED",
    "APPLICATION_WITHDRAWN",
    "APPLICATION_INTERVIEW_SCHEDULED",
    "APPLICATION_INTERVIEW_UPDATED",
    "APPLICATION_SCORED",
    "USER_REGISTERED",
    "EVENT_DEAD_LETTERED",
    "TOPIC_ASSISTANT",
    "ASSISTANT_QUERY",
    "OutboxEvent",
    "stage_event",
    "stage_and_commit",
    "run_outbox_relay",
]
