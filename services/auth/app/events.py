"""Auth service event publisher.

Auth emits ``user.registered`` so downstream services (e.g. analytics) can count
users by role without calling into auth. Staged via the transactional outbox.
"""

from smarthire_common.events import KafkaEventPublisher

from app.config import settings

publisher = KafkaEventPublisher(settings.kafka_bootstrap_servers)


def get_publisher() -> KafkaEventPublisher:
    return publisher
