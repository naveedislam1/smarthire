# Build context = REPO ROOT. docker build -f services/ai-assistant/Dockerfile -t smarthire-ai-assistant .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

WORKDIR /repo
COPY pyproject.toml uv.lock* ./
COPY libs ./libs
COPY services/ai-assistant ./services/ai-assistant

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package smarthire-ai-assistant --no-dev

WORKDIR /repo/services/ai-assistant
EXPOSE 8009
CMD ["uv", "run", "--no-sync", "--package", "smarthire-ai-assistant", \
     "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8009"]
