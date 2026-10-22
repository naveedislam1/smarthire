# Build context = REPO ROOT. docker build -f services/notifications/Dockerfile -t smarthire-notifications .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

WORKDIR /repo
COPY pyproject.toml uv.lock* ./
COPY libs ./libs
COPY services/notifications ./services/notifications

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package smarthire-notifications --no-dev

WORKDIR /repo/services/notifications
EXPOSE 8006
CMD ["uv", "run", "--no-sync", "--package", "smarthire-notifications", \
     "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8006"]
