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

WORKDIR /src/worker_dia

COPY src/transcriber_simple/packages/worker_dia/pyproject.toml \
    src/transcriber_simple/packages/worker_dia/uv.lock \
    src/transcriber_simple/packages/worker_dia/.python-version ./
COPY src/transcriber_simple/packages/common/pyproject.toml  \
    src/transcriber_simple/packages/common/README.md \
        /src/common/

# RUN ls -la /src/worker_dia
# RUN ls -la /src/common

RUN --mount=type=secret,id=gh_token \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package transcriber-simple-worker-dia    

# COPY src/transcriber_simple/packages/common  /src/common
# COPY src/transcriber_simple/packages/worker_dia /src/worker_dia

# RUN --mount=type=cache,target=/root/.cache/uv \
#     uv sync --frozen --no-dev --no-editable --package transcriber-simple-worker-dia

RUN set -eux; \
    SP=$(echo /opt/venv/lib/python3*/site-packages); \
    rm -rf "$SP/torch/include" "$SP/torch/test" \
           "$SP/torch/share"; \
    find /opt/venv -type d \( -name tests -o -name test \) -prune -exec rm -rf {} +; \
    find /opt/venv -name "*.a" -delete    
########################################
#FROM base AS runner
# FROM gcr.io/distroless/base-debian13 AS runner
FROM gcr.io/distroless/cc-debian13 AS runner

# COPY --from=builder /lib/x86_64-linux-gnu/libgcc_s.so.1 /lib/x86_64-linux-gnu/libgcc_s.so.1

ENV PYTHONPATH=/app \
    WORKER_MODEL_PATH=./zipformer \
    WORKER_LOG_LEVEL=info

WORKDIR /app

# Copy uv-managed Python + venv if not copying /root/.local/share/uv
COPY --from=builder /opt/python /opt/python
COPY --from=builder /opt/venv   /opt/venv

COPY src/transcriber_simple/packages/common/src/common  /app/common
COPY src/transcriber_simple/packages/worker_dia/src/worker_dia /app/worker_dia

ARG BUILD_VERSION=dev
ENV BUILD_VERSION=${BUILD_VERSION}

CMD ["/opt/venv/bin/python", "-m", "worker_dia.app"]
