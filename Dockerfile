# syntax=docker/dockerfile:1
# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
# Unified AI-Assisted DevOps Platform - Production Multi-Stage Dockerfile

# ==============================================================================
# Stage 1: Build the distribution wheel
# ==============================================================================
# Pinned to verified multi-arch OCI index digest (3.11.18-slim-trixie).
# Refresh quarterly or on base security updates via:
#   docker buildx imagetools inspect python:3.11-slim
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS builder

WORKDIR /build

# Ensure build tooling is installed
RUN pip install --no-cache-dir --upgrade pip build hatchling

# Copy project metadata and source code required to build the distribution wheel
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src/ ./src/

# Build a clean pure-Python wheel without isolation (using pre-installed hatchling)
RUN python -m build --wheel --no-isolation

# ==============================================================================
# Stage 2a: Hardened, minimal non-root Dashboard API runtime image
# ==============================================================================
# Keep digest synchronized with builder stage above.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS api-runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    LOG_FORMAT="json" \
    API_HOST="0.0.0.0" \
    API_PORT="8000" \
    DASHBOARD_DB_PATH="/app/.devops_ai/dashboard.db" \
    INCIDENT_STORAGE_DIR="/app/.devops_ai/incidents" \
    RAG_VECTOR_STORE_PATH="/app/data/vector_store" \
    PATH="/home/devopsai/.local/bin:${PATH}"

RUN groupadd -g 10001 devopsai && \
    useradd -u 10001 -g devopsai -m -s /bin/bash devopsai

WORKDIR /app

COPY --from=builder /build/dist/*.whl /tmp/

RUN ls -1 /tmp/*.whl >/dev/null && \
    pip install --no-cache-dir "$(ls -1 /tmp/*.whl | head -n 1)[api]" && \
    rm -rf /tmp/*.whl

RUN mkdir -p /app/data/vector_store /app/data/finops /app/.devops_ai/incidents && \
    chown -R devopsai:devopsai /app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=5).read()"]

ENTRYPOINT ["devops-ai"]

CMD ["api", "serve", "--host", "0.0.0.0", "--port", "8000"]

# ==============================================================================
# Stage 2: Hardened, minimal non-root runtime image
# ==============================================================================
# Keep digest synchronized with builder stage above.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS runtime

# Set security and operational environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    LOG_FORMAT="json" \
    METRICS_HOST="0.0.0.0" \
    METRICS_PORT="9090" \
    PROMETHEUS_MULTIPROC_DIR="/app/data/metrics_spool" \
    INCIDENT_STORAGE_DIR="/app/.devops_ai/incidents" \
    RAG_VECTOR_STORE_PATH="/app/data/vector_store" \
    PATH="/home/devopsai/.local/bin:${PATH}"

# Create dedicated non-root user and group with UID/GID 10001
RUN groupadd -g 10001 devopsai && \
    useradd -u 10001 -g devopsai -m -s /bin/bash devopsai

WORKDIR /app

# Copy built wheel from the builder stage
COPY --from=builder /build/dist/*.whl /tmp/

# Install the wheel and its observability dependencies; clean up wheel artifact
RUN ls -1 /tmp/*.whl >/dev/null && \
    pip install --no-cache-dir "$(ls -1 /tmp/*.whl | head -n 1)[observability]" && \
    rm -rf /tmp/*.whl

# Ensure persistent directories exist and are owned by the non-root user
RUN mkdir -p /app/data/metrics_spool /app/.devops_ai/incidents && \
    chown -R devopsai:devopsai /app

# Switch to non-root user (UID:GID 10001:10001)
USER 10001:10001

# Expose default Prometheus metrics server port
EXPOSE 9090

# Periodic health check using the verified CLI health probe command
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["devops-ai", "health", "check"]

# Entrypoint delegates to the devops-ai CLI executable
ENTRYPOINT ["devops-ai"]

# Default command displays CLI usage information
CMD ["--help"]
