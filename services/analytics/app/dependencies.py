"""Analytics service dependencies (JWT verify, DB session, repository)."""

from typing import Annotated

from fastapi import Depends
from smarthire_common.security import build_security
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.repository import AnalyticsRepository

security = build_security(
    public_key=settings.public_key_pem(),
    algorithm=settings.jwt_algorithm,
    token_url=f"{settings.api_v1_prefix}/auth/login",
)


def get_analytics_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AnalyticsRepository:
    return AnalyticsRepository(db)
