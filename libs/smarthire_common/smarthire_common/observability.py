"""Shared observability setup: OpenTelemetry tracing + Prometheus metrics.

A service calls :func:`setup_telemetry(app, service_name, ...)` once in its
``create_app()``. Tracing is exported via OTLP/gRPC to the collector (which fans
out to Jaeger); HTTP metrics are exposed at ``/metrics`` for Prometheus to scrape.

Everything is best-effort: if the OTLP endpoint is unset (e.g. in tests) or the
instrumentation libraries hiccup, the app still starts — observability must never
take a service down (the same fault-isolation principle as the event backbone).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from smarthire_common.logging import get_logger

logger = get_logger(__name__)

_TRACING_STARTED = False


def _init_tracer_provider(service_name: str, otlp_endpoint: str) -> None:
    global _TRACING_STARTED
    if _TRACING_STARTED:
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True))
    )
    trace.set_tracer_provider(provider)
    _TRACING_STARTED = True


def init_tracing(
    service_name: str, otlp_endpoint: str | None, *, engine: Any | None = None
) -> None:
    """Tracing for a process with no web app (e.g. the Temporal worker)."""
    try:
        if otlp_endpoint:
            _init_tracer_provider(service_name, otlp_endpoint)
        if engine is not None:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            SQLAlchemyInstrumentor().instrument(engine=getattr(engine, "sync_engine", engine))
    except Exception as exc:
        logger.warning("Tracing setup skipped for %s: %s", service_name, exc)


def setup_telemetry(
    app: FastAPI,
    *,
    service_name: str,
    otlp_endpoint: str | None = None,
    engine: Any | None = None,
    enabled: bool = True,
) -> None:
    """Instrument a FastAPI app for traces (OTLP) and metrics (/metrics).

    ``engine`` is the service's async SQLAlchemy engine (so DB spans are traced);
    pass it when the service owns a database.
    """
    if not enabled:
        return

    # --- Tracing ---
    try:
        if otlp_endpoint:
            _init_tracer_provider(service_name, otlp_endpoint)

        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app)

        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()

        if engine is not None:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            # Instrument the underlying sync engine of the async engine.
            SQLAlchemyInstrumentor().instrument(
                engine=getattr(engine, "sync_engine", engine)
            )
    except Exception as exc:  # never let instrumentation break startup
        logger.warning("Tracing setup skipped for %s: %s", service_name, exc)

    # --- Metrics (Prometheus /metrics) ---
    try:
        from prometheus_fastapi_instrumentator import Instrumentator

        Instrumentator().instrument(app).expose(
            app, endpoint="/metrics", include_in_schema=False
        )
    except Exception as exc:
        logger.warning("Metrics setup skipped for %s: %s", service_name, exc)
