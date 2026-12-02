# Build context = REPO ROOT. docker build -f services/scoring/Dockerfile -t smarthire-scoring .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

WORKDIR /repo
COPY pyproject.toml uv.lock* ./
COPY libs ./libs
COPY services/scoring ./services/scoring

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package smarthire-scoring --no-dev

WORKDIR /repo/services/scoring
EXPOSE 8005
CMD ["uv", "run", "--no-sync", "--package", "smarthire-scoring", \
     "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8005"]
