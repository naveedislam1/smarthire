"""Scoring service app. Run: uv run uvicorn app.main:app --port 8005

Starts the read-model + scoring consumer as a background task (keeps JobRef/
CandidateRef current and computes ApplicationScore on application.created) plus
the outbox relay that publishes staged application.scored events.
"""

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI
from smarthire_common.events import run_outbox_relay
from smarthire_common.exceptions import register_exception_handlers
from smarthire_common.logging import configure_logging, get_logger
from smarthire_common.observability import setup_telemetry
from sqlalchemy import text

from app.config import settings
from app.consumers import run_scoring_consumer
from app.database import SessionFactory, engine
from app.events import publisher
from app.router import router as scores_router

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    await publisher.start()
    consumer_task = asyncio.create_task(
        run_scoring_consumer(settings.kafka_bootstrap_servers)
    )
    # start outbox relay for staged scoring events
    stop_event = None
    try:
        stop_event = asyncio.Event()
        asyncio.create_task(
            run_outbox_relay(SessionFactory, publisher, shutdown_event=stop_event)
        )
    except Exception:
        logger.exception("Failed to start outbox relay in scoring service")
    logger.info("Starting %s (+ scoring consumer)", settings.service_name)
    yield
    consumer_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await consumer_task
    if stop_event is not None:
        stop_event.set()
    await publisher.stop()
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
    app.include_router(scores_router, prefix=settings.api_v1_prefix)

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
