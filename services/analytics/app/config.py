"""Analytics service settings."""

from functools import lru_cache

from pydantic import Field
from smarthire_common.config import BaseServiceSettings


class AnalyticsSettings(BaseServiceSettings):
    service_name: str = "smarthire-analytics"
    database_url: str = Field(
        default="postgresql+asyncpg://smarthire:smarthire@localhost:5439/analytics"
    )


@lru_cache
def get_settings() -> AnalyticsSettings:
    return AnalyticsSettings()


settings = get_settings()
