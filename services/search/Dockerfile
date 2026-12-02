# Build context = REPO ROOT. docker build -f services/search/Dockerfile -t smarthire-search .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

WORKDIR /repo
COPY pyproject.toml uv.lock* ./
COPY libs ./libs
COPY services/search ./services/search

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package smarthire-search --no-dev

WORKDIR /repo/services/search
EXPOSE 8008
CMD ["uv", "run", "--no-sync", "--package", "smarthire-search", \
     "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8008"]
