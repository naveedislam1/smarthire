"""Search service app. Run: uv run uvicorn app.main:app --port 8008

Starts the index-maintenance consumer as a background task so the Qdrant index
stays current from job.*/candidate.* events. Qdrant is the only store — there is
no SQL database.
"""

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from smarthire_common.exceptions import register_exception_handlers
from smarthire_common.logging import configure_logging, get_logger
from smarthire_common.observability import setup_telemetry

from app.config import settings
from app.consumers import run_search_consumer
from app.embedder import get_embedder
from app.router import router as search_router
from app.vectorstore import ensure_collections, get_client

logger = get_logger(__name__)


async def _warm_up_embedder() -> None:
    """Load (and, on first run, download) the embedding model at startup instead of
    during the first user request, which would time out at the gateway."""
    try:
        await asyncio.to_thread(get_embedder().embed, ["warm up"])
        logger.info("Embedding model ready")
    except Exception:
        logger.exception("Embedding model warm-up failed; it will load on first use")


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    # Best-effort: don't let a transient Qdrant hiccup block startup.
    try:
        ensure_collections()
    except Exception:
        logger.exception("Failed to ensure Qdrant collections at startup")
    consumer_task = asyncio.create_task(
        run_search_consumer(settings.kafka_bootstrap_servers)
    )
    warmup_task = asyncio.create_task(_warm_up_embedder())
    logger.info("Starting %s (+ search index consumer)", settings.service_name)
    yield
    for task in (consumer_task, warmup_task):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    app = FastAPI(title=settings.service_name, version="0.1.0", lifespan=lifespan)
    register_exception_handlers(app)
    setup_telemetry(
        app,
        service_name=settings.service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        engine=None,
        enabled=settings.otel_enabled,
    )
    app.include_router(search_router, prefix=settings.api_v1_prefix)

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    @app.get("/ready", tags=["meta"])
    async def ready():
        try:
            get_client().get_collections()
        except Exception:
            return JSONResponse(
                status_code=503, content={"status": "unavailable"}
            )
        return {"status": "ready"}

    return app


app = create_app()
