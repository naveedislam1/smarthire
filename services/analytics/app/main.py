"""Analytics service app. Run: uv run uvicorn app.main:app --port 8007

Terminal consumer: a background task subscribes to every domain topic and keeps
the fact tables current; the HTTP side serves computed metrics. There is no
outbox/publisher and no observability wiring here.
"""

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI
from smarthire_common.events import run_consumer
from smarthire_common.exceptions import register_exception_handlers
from smarthire_common.logging import configure_logging, get_logger
from smarthire_common.observability import setup_telemetry
from sqlalchemy import text

from app import consumers
from app.config import settings
from app.consumers import ANALYTICS_TOPICS, CONSUMER_GROUP, handle_event
from app.database import engine
from app.router import router as analytics_router

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    consumer_task = asyncio.create_task(
        run_consumer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            topics=ANALYTICS_TOPICS,
            group_id=CONSUMER_GROUP,
            handler=handle_event,
        )
    )
    logger.info("Starting %s (+ analytics consumer)", settings.service_name)
    yield
    consumer_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await consumer_task
    close = getattr(consumers.event_store, "close", None)
    if close is not None:
        await close()
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.service_name, version="0.1.0", lifespan=lifespan)
    register_exception_handlers(app)
    setup_telemetry(
        app,
        service_name=settings.service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        engine=engine,
        enabled=settings.otel_enabled,
    )
    app.include_router(analytics_router, prefix=settings.api_v1_prefix)

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    @app.get("/ready", tags=["meta"])
    async def ready() -> dict[str, str]:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ready"}

    return app


app = create_app()
