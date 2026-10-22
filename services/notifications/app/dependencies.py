"""Notifications service dependencies (JWT verify, DB session, repository)."""

from typing import Annotated

from fastapi import Depends
from smarthire_common.security import build_security
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.repository import NotificationRepository

security = build_security(
    public_key=settings.public_key_pem(),
    algorithm=settings.jwt_algorithm,
    token_url=f"{settings.api_v1_prefix}/auth/login",
)


def get_notification_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> NotificationRepository:
    return NotificationRepository(db)
