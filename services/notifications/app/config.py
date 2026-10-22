"""Notifications service settings."""

from functools import lru_cache

from pydantic import Field
from smarthire_common.config import BaseServiceSettings


class NotificationsSettings(BaseServiceSettings):
    service_name: str = "smarthire-notifications"
    database_url: str = Field(
        default="postgresql+asyncpg://smarthire:smarthire@localhost:5438/notifications"
    )


@lru_cache
def get_settings() -> NotificationsSettings:
    return NotificationsSettings()


settings = get_settings()
