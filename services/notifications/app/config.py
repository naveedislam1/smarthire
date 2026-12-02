"""Notifications service settings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from smarthire_common.config import BaseServiceSettings


class NotificationsSettings(BaseServiceSettings):
    service_name: str = "smarthire-notifications"
    database_url: str = Field(
        default="postgresql+asyncpg://smarthire:smarthire@localhost:5438/notifications"
    )

    # --- Email ---
    # "log" only logs each notification; "smtp" emails it.
    notification_channel: Literal["log", "smtp"] = "log"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_from: str = "SmartHire <no-reply@smarthire.local>"
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = False


@lru_cache
def get_settings() -> NotificationsSettings:
    return NotificationsSettings()


settings = get_settings()
