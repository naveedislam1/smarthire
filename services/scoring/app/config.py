"""Scoring service settings."""

from functools import lru_cache

from pydantic import Field
from smarthire_common.config import BaseServiceSettings


class ScoringSettings(BaseServiceSettings):
    service_name: str = "smarthire-scoring"
    database_url: str = Field(
        default="postgresql+asyncpg://smarthire:smarthire@localhost:5437/scoring"
    )


@lru_cache
def get_settings() -> ScoringSettings:
    return ScoringSettings()


settings = get_settings()
