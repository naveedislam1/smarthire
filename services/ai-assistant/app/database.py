"""AI assistant database wiring."""

from smarthire_common.database import (
    Base,
    make_engine,
    make_get_db,
    make_session_factory,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings

engine = make_engine(settings.database_url, echo=False)
SessionFactory = make_session_factory(engine)
get_db = make_get_db(SessionFactory)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """FastAPI dependency: the session factory (streaming responses and the
    background worker open their own sessions, so they need the factory, not a
    request-scoped session). Overridden in tests."""
    return SessionFactory


__all__ = ["Base", "engine", "SessionFactory", "get_db", "get_session_factory"]
