"""AI assistant service app. Run: uv run uvicorn app.main:app --port 8009

Background tasks started in the lifespan:
* the read-model consumer (job.*, candidate.*, application.scored);
* the outbox relay publishing ``assistant.query`` usage events;
* the task worker executing ``?mode=async`` assistant requests.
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
from app.consumers import run_assistant_consumer
from app.database import SessionFactory, engine
from app.dependencies import publisher, set_task_notifier
from app.llm import get_provider
from app.retrieval import get_retriever
from app.router import router as assistant_router
from app.service import AssistantService
from app.worker import TaskWorker

logger = get_logger(__name__)


async def _warm_up_embedder() -> None:
    """Download/load the embedding model at startup (cached in a volume), not during
    the first shortlist request, which would exceed the gateway timeout."""
    try:
        from app.retrieval import FastEmbedEmbedder

        await asyncio.to_thread(FastEmbedEmbedder().embed, ["warm up"])
        logger.info("Embedding model ready")
    except Exception:
        logger.exception("Embedding model warm-up failed; it will load on first use")


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    await publisher.start()
    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(_warm_up_embedder()),
        asyncio.create_task(run_assistant_consumer(settings.kafka_bootstrap_servers)),
        asyncio.create_task(run_outbox_relay(SessionFactory, publisher, shutdown_event=stop)),
    ]
    if settings.worker_enabled:
        worker = TaskWorker(
            AssistantService(SessionFactory, get_provider(), get_retriever()),
            SessionFactory,
            concurrency=settings.worker_concurrency,
            poll_seconds=settings.worker_poll_seconds,
            lease_seconds=settings.task_lease_seconds,
        )
        set_task_notifier(worker.notify)
        tasks.append(asyncio.create_task(worker.run(stop)))
    logger.info(
        "Starting %s (LLM provider: %s, model: %s)",
        settings.service_name, settings.llm_provider, settings.llm_model,
    )
    yield
    stop.set()
    set_task_notifier(None)
    for task in tasks:
        task.cancel()
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await task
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
    app.include_router(assistant_router, prefix=settings.api_v1_prefix)

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    @app.get("/ready", tags=["meta"])
    async def ready() -> dict[str, str]:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ready", "llm_provider": settings.llm_provider}

    return app


app = create_app()
