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
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_INSTALL_DIR=/opt/python

WORKDIR /src

COPY src/transcriber_simple/pyproject.toml src/transcriber_simple/uv.lock src/transcriber_simple/.python-version ./
COPY src/transcriber_simple/packages/common/pyproject.toml  packages/common/pyproject.toml
COPY src/transcriber_simple/packages/gateway/pyproject.toml packages/gateway/pyproject.toml
COPY src/transcriber_simple/packages/worker/pyproject.toml  packages/worker/pyproject.toml

RUN --mount=type=secret,id=gh_token \
    --mount=type=cache,target=/root/.cache/uv \
    GIT_CONFIG_COUNT=1 \
    GIT_CONFIG_KEY_0="url.https://x-access-token:$(cat /run/secrets/gh_token)@github.com/.insteadOf" \
    GIT_CONFIG_VALUE_0="https://github.com/" \
    uv sync --frozen --no-dev --no-install-workspace --package transcriber-simple-worker    

COPY src/transcriber_simple/packages/common  packages/common
COPY src/transcriber_simple/packages/worker packages/worker

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package transcriber-simple-worker

RUN set -eux; \
    SP=$(echo /opt/venv/lib/python3*/site-packages); \
    rm -rf "$SP/torch/include" "$SP/torch/test" \
           "$SP/torch/share" "$SP/torch/testing/_internal"; \
    find /opt/venv -type d \( -name tests -o -name test \) -prune -exec rm -rf {} +; \
    find /opt/venv -name "*.a" -delete    
########################################
#FROM base AS runner
# FROM gcr.io/distroless/base-debian13 AS runner
FROM gcr.io/distroless/cc-debian13 AS runner

# COPY --from=builder /lib/x86_64-linux-gnu/libgcc_s.so.1 /lib/x86_64-linux-gnu/libgcc_s.so.1

ARG BUILD_VERSION=dev
ENV BUILD_VERSION=${BUILD_VERSION} \
    PYTHONPATH=/app

ENV WORKER_MODEL_PATH=./zipformer \
    WORKER_WORKERS=1 \
    WORKER_LOG_LEVEL=info \
    WORKER_UPLOAD_DIR=/data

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

CMD ["/opt/venv/bin/python", "-m", "worker.app"]
