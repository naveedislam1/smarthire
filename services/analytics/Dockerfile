# Build context = REPO ROOT. docker build -f services/analytics/Dockerfile -t smarthire-analytics .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

WORKDIR /repo
COPY pyproject.toml uv.lock* ./
COPY libs ./libs
COPY services/analytics ./services/analytics

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package smarthire-analytics --no-dev

WORKDIR /repo/services/analytics
EXPOSE 8007
# Migrate this service's own database, then serve (idempotent; safe on every start).
CMD ["sh", "-c", "uv run --no-sync --package smarthire-analytics alembic upgrade head && exec uv run --no-sync --package smarthire-analytics uvicorn app.main:app --host 0.0.0.0 --port 8007"]
