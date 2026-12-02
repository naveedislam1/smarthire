"""Shared structured (JSON) logging with OpenTelemetry trace correlation.

Logs are emitted as one JSON object per line so they are machine-parseable by a
log pipeline. When a request is being traced, each line carries the active
``trace_id``/``span_id`` so logs can be correlated with traces in Jaeger.

The OpenTelemetry import is optional: if the package is not installed the
formatter simply omits the trace fields, so logging never hard-depends on otel.
"""

import datetime as _dt
import json
import logging

try:  # optional — logging must work even without OpenTelemetry installed
    from opentelemetry import trace as _otel_trace
except Exception:  # pragma: no cover - otel is a normal dependency, but be safe
    _otel_trace = None

_RESERVED = set(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    """Render a log record as a single JSON line (+ trace correlation)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": _dt.datetime.fromtimestamp(
                record.created, tz=_dt.UTC
            ).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)

        # Trace correlation (only when there is an active recording span).
        if _otel_trace is not None:
            span = _otel_trace.get_current_span()
            ctx = span.get_span_context() if span else None
            if ctx is not None and getattr(ctx, "trace_id", 0):
                payload["trace_id"] = format(ctx.trace_id, "032x")
                payload["span_id"] = format(ctx.span_id, "016x")

        # Any structured extras passed via logging `extra=`.
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value

        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = [handler]
        lg.propagate = False
        lg.setLevel(level.upper())


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
