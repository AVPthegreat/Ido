# Convenience targets. On Windows without `make`, run the underlying commands
# directly (see docs/runbook.md). Everything here is also runnable via `uv run`.

.PHONY: dev worker proof-worker test lint fmt typecheck compose-infra compose-up compose-down migrate migration check-config demo demo-single demo-day

# Run the API locally (needs postgres+redis running, e.g. `make compose-infra`)
dev:
	uvicorn ido.api.app:app --reload --port 8000

# Run the RQ worker locally (queues from IDO_WORKER_QUEUES, default review,fix)
worker:
	python -m ido.queue.worker

# Run the proof worker locally: proof jobs only, never reviews (docs/proof.md)
proof-worker:
	IDO_WORKER_QUEUES=proof python -m ido.queue.worker

# Offline end-to-end demo: shipped diff, canned model answers, real gates/storage/audit
demo:
	uv run ido demo --pipeline multi

demo-single:
	uv run ido demo --pipeline single

# Demo day, offline: the four PRs of examples/demo-day (docs/DEMO_DAY_RUNBOOK.md)
demo-day:
	timeout 120 uv run ido demo-day

# Start only postgres + redis on 127.0.0.1 (local dev without containerized app)
compose-infra:
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres redis

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down

# Apply all pending migrations
migrate:
	alembic upgrade heads

# Create a new migration: make migration name="add_findings_table"
migration:
	alembic revision -m "$(name)"

test:
	pytest

lint:
	ruff check .

fmt:
	ruff format .
	ruff check --fix .

typecheck:
	mypy

check-config:
	python -m ido.cli check-config
