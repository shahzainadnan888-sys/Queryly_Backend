# syntax=docker/dockerfile:1.7

# ----------------------------------------------------------------------
# Builder — resolve and install dependencies into a self-contained venv.
#
# Split from the runtime stage so the final image carries no compiler, no uv
# and no lock file: fewer packages in the image is fewer things to patch.
# ----------------------------------------------------------------------
FROM python:3.13-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /build

# Dependencies are installed from the lock file *before* the source is copied,
# so editing application code does not invalidate this layer.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# ----------------------------------------------------------------------
# Runtime — the venv plus the application, running unprivileged.
# ----------------------------------------------------------------------
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_ENV=production

# curl is kept for the container health check below; nothing else is added.
RUN apt-get update \
    && apt-get install --no-install-recommends -y curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 queryly

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=queryly:queryly app ./app
COPY --chown=queryly:queryly db ./db
COPY --chown=queryly:queryly alembic.ini ./
COPY --chown=queryly:queryly scripts ./scripts

# Writable paths the application owns. Both are mount points in production;
# creating them here keeps a bare `docker run` working.
RUN mkdir -p /app/logs /app/media && chown -R queryly:queryly /app/logs /app/media

USER queryly
EXPOSE 8000

# Liveness only: readiness is the orchestrator's call and lives at
# /api/v1/health/ready, which fails while a dependency is down.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl --fail --silent http://localhost:8000/api/v1/health/live || exit 1

# One worker per container. Scaling is horizontal — the metrics are per-process
# and the rate limiter is shared through Redis, so N containers behave like one
# service rather than N services with N different limits.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
