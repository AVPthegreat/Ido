# syntax=docker/dockerfile:1
# One image, three commands (see docker-compose.yml):
#   migrate: alembic upgrade head
#   api:     uvicorn ido.api.app:app --host 0.0.0.0 --port 8000
#   worker:  python -m ido.queue.worker            (queues from IDO_WORKER_QUEUES)
# Pinned base tools so builds are reproducible.

FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev
COPY src ./src
COPY README.md ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim
# git: the fix workflow validates patches with `git apply`; `ido demo` builds a repo.
# idoproof (10002): a separate uid with nothing of its own for proof tests
# (docs/proof.md), used only when the worker runs as root with IDO_PROOF_JAIL_UID=10002
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 ido \
    && useradd --system --uid 10001 --gid ido --create-home ido \
    && groupadd --system --gid 10002 idoproof \
    && useradd --system --uid 10002 --gid idoproof --no-create-home \
       --shell /usr/sbin/nologin idoproof
# Static analysis (spec TR-004): Semgrep pinned, in its own venv so its
# dependency pins never clash with the app's. CodeQL is opt-in and not baked
# in (~1 GB): mount the pinned bundle (2.27.3) and set IDO_CODEQL_ENABLED=true,
# IDO_CODEQL_BIN=/opt/codeql/codeql.
ARG SEMGREP_VERSION=1.180.0
RUN python -m venv /opt/semgrep \
    && /opt/semgrep/bin/pip install --no-cache-dir "semgrep==${SEMGREP_VERSION}" \
    && /opt/semgrep/bin/semgrep --version
# Proof-carrying findings (docs/proof.md, off by default): proof tests run
# with this interpreter inside Ido's jail, in its own venv so a PR's test sees
# pytest and the standard library, not Ido's packages.
ARG PROOF_PYTEST_VERSION=9.1.1
RUN python -m venv /opt/proof \
    && /opt/proof/bin/pip install --no-cache-dir "pytest==${PROOF_PYTEST_VERSION}" \
    && /opt/proof/bin/python -m pytest --version
WORKDIR /app
COPY --from=builder --chown=ido:ido /app /app
COPY --chown=ido:ido alembic ./alembic
COPY --chown=ido:ido alembic.ini ./alembic.ini
# uid/gid 10001 are fixed so a host-side secret file (the GitHub App key,
# mode 600) can be owned by exactly this user: see docs/DEPLOY.md
ENV PATH="/app/.venv/bin:/opt/semgrep/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    IDO_APP_ENV=prod \
    IDO_SEMGREP_BIN=/opt/semgrep/bin/semgrep \
    IDO_PROOF_PYTHON=/opt/proof/bin/python
USER ido
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import sys,httpx; sys.exit(0 if httpx.get('http://localhost:8000/healthz', timeout=3).status_code==200 else 1)" || exit 1
CMD ["uvicorn", "ido.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
