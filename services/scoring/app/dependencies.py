"""Scoring service dependencies (JWT verify, DB session, service)."""

from typing import Annotated

from fastapi import Depends
from smarthire_common.security import build_security
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.repository import ScoreRepository
from app.service import ScoreService

security = build_security(
    public_key=settings.public_key_pem(),
    algorithm=settings.jwt_algorithm,
    token_url=f"{settings.api_v1_prefix}/auth/login",
)


def get_score_service(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ScoreService:
    return ScoreService(ScoreRepository(db))
