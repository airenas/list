########################################
FROM debian:trixie-slim AS base

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

########################################
FROM base AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_INSTALL_DIR=/opt/python

WORKDIR /src

COPY src/transcriber_simple/pyproject.toml src/transcriber_simple/uv.lock ./
COPY src/transcriber_simple/packages/common/pyproject.toml  packages/common/pyproject.toml
COPY src/transcriber_simple/packages/gateway/pyproject.toml packages/gateway/pyproject.toml
COPY src/transcriber_simple/packages/worker/pyproject.toml  packages/worker/pyproject.toml

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package transcriber-simple-gateway

# 2) Source layer: only what gateway needs (not worker)
COPY src/transcriber_simple/packages/common  packages/common
COPY src/transcriber_simple/packages/gateway packages/gateway

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package transcriber-simple-gateway
########################################
# FROM base AS runner
FROM gcr.io/distroless/base-debian13 AS runner

COPY --from=builder /lib/x86_64-linux-gnu/libgcc_s.so.1 /lib/x86_64-linux-gnu/libgcc_s.so.1

ARG BUILD_VERSION=dev
ENV BUILD_VERSION=${BUILD_VERSION} \
    PYTHONPATH=/app
EXPOSE 8000
ENV SERVER_PORT=8000 \
    SERVER_PATH_PREFIX=/tr01 \
    SERVER_RELOAD=false \
    SERVER_WORKERS=2 \
    SERVER_LOG_LEVEL=info \
    SERVER_UPLOAD_DIR=./uploads

# Redis Configuration
ENV REDIS_HOST=redis \
    REDIS_PORT=6379 \
    REDIS_DB=0 \
    REDIS_SOCKET_TIMEOUT=5 \
    REDIS_SOCKET_CONNECT_TIMEOUT=5 \
    REDIS_MAX_CONNECTIONS=50

# Job Configuration
ENV JOB_TIMEOUT=3600 \
    JOB_RESULT_TTL=86400 \
    JOB_FAILURE_TTL=259200 \
    JOB_MAX_RETRIES=3 \
    JOB_RETRY_DELAY=60 \
    JOB_MAX_FILE_SIZE=100000000


WORKDIR /app

# Copy uv-managed Python + venv if not copying /root/.local/share/uv
COPY --from=builder /opt/python /opt/python
COPY --from=builder /opt/venv   /opt/venv

CMD ["/opt/venv/bin/uvicorn", "gateway.app:app", "--host", "0.0.0.0", "--port", "8000"]
