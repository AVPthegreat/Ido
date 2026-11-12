# syntax=docker/dockerfile:1
# One image, two commands:
#   api:    uvicorn ido.api.app:app --host 0.0.0.0 --port 8000
#   worker: python -m ido.queue.worker

FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev
COPY src ./src
COPY README.md ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim
RUN groupadd --system ido && useradd --system --gid ido ido
# Static analysis (spec TR-004): Semgrep pinned, in its own venv so its
# dependency pins never clash with the app's. CodeQL is opt-in and not baked
# in (~1 GB): mount the pinned bundle (2.27.3) and set IDO_CODEQL_ENABLED=true,
# IDO_CODEQL_BIN=/opt/codeql/codeql.
ARG SEMGREP_VERSION=1.180.0
RUN python -m venv /opt/semgrep \
    && /opt/semgrep/bin/pip install --no-cache-dir "semgrep==${SEMGREP_VERSION}" \
    && /opt/semgrep/bin/semgrep --version
WORKDIR /app
COPY --from=builder --chown=ido:ido /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    IDO_SEMGREP_BIN=/opt/semgrep/bin/semgrep
USER ido
EXPOSE 8000
CMD ["uvicorn", "ido.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
