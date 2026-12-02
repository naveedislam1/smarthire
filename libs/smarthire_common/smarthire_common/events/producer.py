"""Fail-soft Kafka event publisher.

A Kafka outage must not break the owning service, so publish failures are logged
and swallowed (the API still succeeds); services that need delivery guarantees go
through the transactional outbox, whose relay uses ``try_publish``.

Every message is keyed by the aggregate it is about (the job, candidate or
application id), so topics can have many partitions — and consumers can scale out
— while each aggregate's events stay in order on one partition.
"""

from aiokafka import AIOKafkaProducer

from smarthire_common.events import EventEnvelope
from smarthire_common.logging import get_logger

logger = get_logger(__name__)

_KEY_FIELDS = ("application_id", "id", "job_id", "candidate_id")


def partition_key(envelope: EventEnvelope) -> bytes | None:
    """The aggregate id the event is about; same key → same partition → order."""
    for field in _KEY_FIELDS:
        value = envelope.data.get(field)
        if value:
            return str(value).encode()
    return None


class KafkaEventPublisher:
    def __init__(self, bootstrap_servers: str) -> None:
        self._bootstrap = bootstrap_servers
        self._producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        self._producer = AIOKafkaProducer(bootstrap_servers=self._bootstrap)
        try:
            await self._producer.start()
            logger.info("Kafka producer connected to %s", self._bootstrap)
        except Exception as exc:  # broker not up yet — stay fail-soft
            logger.warning("Kafka producer could not start: %s", exc)
            self._producer = None

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None

    async def publish(self, topic: str, envelope: EventEnvelope) -> None:
        if self._producer is None:
            logger.warning("Kafka unavailable; dropped event %s", envelope.type)
            return
        try:
            await self._producer.send_and_wait(
                topic, envelope.model_dump_json().encode(), key=partition_key(envelope)
            )
        except Exception as exc:
            logger.warning("Failed to publish %s: %s", envelope.type, exc)

    async def try_publish(self, topic: str, envelope: EventEnvelope) -> bool:
        """Attempt to publish and return True on success, False on failure.

        This variant is used by an outbox relay which needs an explicit
        success/failure signal to mark persisted outbox rows as published.
        """
        if self._producer is None:
            logger.warning("Kafka unavailable; cannot publish event %s", envelope.type)
            return False
        try:
            await self._producer.send_and_wait(
                topic, envelope.model_dump_json().encode(), key=partition_key(envelope)
            )
            return True
        except Exception as exc:
            logger.warning("Failed to publish %s: %s", envelope.type, exc)
            return False
