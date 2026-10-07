# Convenience targets. On Windows without `make`, run the underlying commands
# directly (see docs/runbook.md). Everything here is also runnable via `uv run`.

.PHONY: dev worker test lint fmt typecheck compose-up compose-down migrate migration check-config

# Run the API locally (needs postgres+redis running, e.g. `make compose-infra`)
dev:
	uvicorn ido.api.app:app --reload --port 8000

# Run the RQ worker locally
worker:
	python -m ido.queue.worker

# Start only postgres + redis (for local dev without containerized app)
compose-infra:
	docker compose up -d postgres redis

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down

# Apply all pending migrations
migrate:
	alembic upgrade head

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
