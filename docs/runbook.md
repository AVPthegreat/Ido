# Local Development Runbook

## Prerequisites

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Docker (Docker Desktop on Windows) for Postgres + Redis
- Git

## First-time setup

```bash
git clone <your-repo-url> && cd ido
uv sync                       # creates .venv, installs deps + dev tools
cp .env.example .env          # defaults point at localhost
docker compose up -d postgres redis
uv run alembic upgrade head   # baseline migration
```

Sanity check:

```bash
uv run ido check-config       # resolved settings, secrets masked
uv run pytest                 # should be green without any services running
docker compose ps             # postgres + redis healthy
curl http://localhost:8000/healthz   # after starting the API (below)
```

## Daily loop

```bash
# API with autoreload
uv run uvicorn ido.api.app:app --reload --port 8000

# Worker (separate terminal; does nothing useful until Phase 1 jobs exist,
# but must boot, connect to Redis, and sit idle without crashing)
uv run python -m ido.queue.worker
```

`make` equivalents (if you have make — on Windows without it, run the raw
commands above): `make dev`, `make worker`, `make test`, `make lint`,
`make fmt`, `make typecheck`, `make migrate`, `make compose-infra`.

## Full containerized stack

```bash
docker compose up -d --build
curl http://localhost:8000/readyz   # {"status":"ok","checks":{"postgres":"ok","redis":"ok"}}
docker compose logs -f api worker
```

## Migrations

```bash
uv run alembic upgrade head                    # apply
uv run alembic revision -m "add findings"      # create (edit by hand; autogenerate comes with Phase 1 models)
uv run alembic downgrade -1                    # rollback one
```

The URL comes from `IDO_DATABASE_URL` (env or `.env`) — never from alembic.ini.

## Testing

```bash
uv run pytest                      # everything; no network, no services
uv run pytest tests/unit -k signature
```

Integration tests fake the readiness dependencies, so Postgres/Redis are NOT
required in CI or local test runs.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `readyz` says postgres down | Is `docker compose up -d postgres` running? Port 5432 free? |
| `readyz` says redis down | Same for redis; port 6379 free? |
| Port already in use (Windows) | Stop the local service or change the host port in docker-compose.yml (`"5433:5432"`) and IDO_DATABASE_URL accordingly |
| `uv: command not found` | Install: `pip install uv` or the installer at https://docs.astral.sh/uv/ |
| Worker exits immediately | Check IDO_REDIS_URL; worker needs Redis at boot |
| Alembic `FAILED: Connection refused` | Postgres not up yet — wait for healthy: `docker compose ps` |

## What's intentionally missing (Phase 0)

No webhook endpoint, no GitHub client, no agents, no worker jobs. Phase 0
proves the skeleton only; the vertical slice arrives in Phase 1 per
[DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md).
