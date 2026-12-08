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
uv run alembic upgrade head   # baseline + Phase 1 schema
```

Sanity check:

```bash
uv run ido check-config       # resolved settings, secrets masked
uv run pytest                 # should be green without any services running
docker compose ps             # postgres + redis healthy
curl http://localhost:8000/healthz   # after starting the API (below)
```

## The primary iteration loop: `ido review-local` (Phase 1)

The whole review pipeline runs against a local git diff — no GitHub, no
webhook tunnel, no posting. This is how you develop and tune prompts.

```bash
# real LLM (set IDO_LLM_* in .env first)
uv run ido review-local --repo . --base main --head feature

# free re-runs: responses cached on disk keyed by prompt hash
uv run ido review-local --repo . --base main --head feature --cache

# fully offline demo (canned response, no API key)
uv run ido review-local --repo . --base main --head feature --fake

# also write the markdown report to a file
uv run ido review-local --repo . --base main --head feature --out report.md
```

State (review, findings, gate checks, audit trail) lands in a local sqlite
DB at `<repo>/.ido/local.db` — identical pipeline code to the GitHub path;
only the posting step is skipped.

## Benchmark and eval harness

The benchmark is `bench_v1` (45 cases); the old 14-case `tiny` set is a smoke test only. See
`docs/report/bench.md` and `docs/report/FINAL_REPORT.md` section 8.

```bash
# LLM-free baselines (measured; updates eval/results/bench/latest.json)
uv run ido eval run --config static,signals

# the LLM pipelines with the worker's per-agent routing (needs IDO_LLM_API_KEY; capped by --max-usd)
uv run ido eval run --config static,single,multi,multi-mcp --llm real --max-usd 15

# plumbing check only, no key (reports marked FAKE, never shown on the dashboard)
uv run ido eval run --config single,multi --llm fake

# the old tiny harness (real model or the machinery-only oracle)
uv run ido eval tiny --runs 3
uv run ido eval tiny --llm oracle --no-db
```

Never compare a fake or oracle report with a real one: they prove the machinery, not quality. A
prompt edit (bump PROMPT_VERSION) should move the numbers in the next real run.

## Context v1, G3, learnings (Phase 6)

- `IDO_CONTEXT_VERSION=v1` enriches prompts with related-file tracing
  (imports of changed modules fetched at head, capped by
  `IDO_RELATED_FILES_MAX`, default 3). v0 (diff only) remains the default
  until the A/B says otherwise.
- G3 static corroboration runs automatically in the multi pipeline: a
  signal match near a finding's anchor adds a "Corroborated by static
  scan" line and a gate_check row — evidence only, never a verdict.
- Learnings v0: verifier-rejected findings are remembered per repo and
  near-identical repeats are suppressed before the verifier runs
  (audited `learnings_suppressed`, gate_check `learnings`).

## Benchmark runs (Qodo PR-Review-Bench)

```bash
# offline (fixture-shaped JSON with inline files) — for holdout building
uv run python -c "from pathlib import Path; import sys; sys.path.insert(0,'eval/adapters'); ..."
# the adapter (eval/adapters/qodo_bench.py) maps bench records -> harness
# Cases; a live run = pass a GitHubClient (needs network + the bench repos)
```

Compare two runs (the before/after table):

```bash
uv run ido eval-compare eval/results/<old>.json eval/results/<new>.json
```

Holdout discipline: keep a private set of cases out of every tuning
decision; only report on it when a phase ships. The tiny dataset is the
tuning set; build holdouts as separate JSON files in the same schema.

## Daily loop with services

```bash
# API with autoreload
uv run uvicorn ido.api.app:app --reload --port 8000

# Worker (separate terminal) — consumes the review and fix queues
uv run python -m ido.queue.worker

# Proof worker (only with IDO_PROOF_ENABLED=true) — proof jobs only, never reviews
IDO_WORKER_QUEUES=proof uv run python -m ido.queue.worker
```

`make` equivalents (if you have make — on Windows without it, run the raw
commands above): `make dev`, `make worker`, `make proof-worker`, `make test`, `make lint`,
`make fmt`, `make typecheck`, `make migrate`, `make compose-infra`.

## Reviewing a PR without a webhook: manual trigger

With API + worker + Postgres + Redis up, and the repo already known to Ido
(from one delivered webhook), trigger a review directly:

```bash
curl -X POST http://localhost:8000/api/admin/reviews \
  -H "Authorization: Bearer $IDO_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"repo": "your-org/your-repo", "pr_number": 7}'

# then poll
curl -H "Authorization: Bearer $IDO_ADMIN_TOKEN" \
  http://localhost:8000/api/admin/jobs/<job_id>
```

## Wiring the real GitHub loop (demo setup)

1. Create a GitHub App (Settings → Developer settings → GitHub Apps):
   - Webhook URL: your smee.io / cloudflared tunnel URL + `/api/webhooks/github`
   - Webhook secret: same value as `IDO_GITHUB_WEBHOOK_SECRET`
   - Permissions: pull requests (read+write), contents (read), issues (write)
   - Subscribe: pull_request
2. Install the App on a test repo/org; note the installation id.
3. Fill `.env`: `IDO_GITHUB_APP_ID`, `IDO_GITHUB_PRIVATE_KEY_PATH` (downloaded
   `.pem`), and for token-free local dev you can instead set
   `IDO_GITHUB_TOKEN` to a PAT (installation auth is skipped).
4. Fill the LLM keys: `IDO_LLM_API_KEY`, `IDO_LLM_MODEL`, optionally
   `IDO_LLM_BASE_URL` (any OpenAI-compatible provider).
5. `docker compose up -d --build` → open a PR on the test repo → watch
   `docker compose logs -f api worker` → comments appear within ~2 min.

## Full containerized stack

```bash
docker compose up -d --build
curl http://localhost:8000/readyz   # {"status":"ok","checks":{"postgres":"ok","redis":"ok"}}
docker compose logs -f api worker
```

## Migrations

```bash
uv run alembic upgrade head                    # apply
uv run alembic revision -m "add x"             # create (edit by hand)
uv run alembic downgrade -1                    # rollback one
```

The URL comes from `IDO_DATABASE_URL` (env or `.env`) — never from alembic.ini.

## Testing

```bash
uv run pytest                      # everything; no network, no services
uv run pytest tests/unit -k gate
uv run pytest tests/integration -k review_local
```

All tests run against sqlite with fakes for GitHub/LLM/Redis — CI needs no
services. Integration tests cover the full slice: webhook → job → pipeline →
gate → poster, duplicate deliveries, bad-anchor rejection, audit trail.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `readyz` says postgres down (it shows only the exception type; the message is in the api log) | Is `docker compose up -d postgres` running? Port 5432 free? |
| `readyz` says redis down | Same for redis; port 6379 free? |
| Webhook 401 | Signature mismatch: `IDO_GITHUB_WEBHOOK_SECRET` must equal the App's webhook secret exactly |
| Webhook 503 | `IDO_GITHUB_WEBHOOK_SECRET` not set — fail closed by design |
| Reviews never run | Worker up? `docker compose logs worker`. Job stuck queued = Redis/worker down |
| `llm_model not configured` | Set `IDO_LLM_MODEL` (and provider key/base URL) in `.env` |
| `installation auth needs ...` | Set App id + key path, or use `IDO_GITHUB_TOKEN` PAT for local dev |
| Port already in use (Windows) | Stop the local service or change the host port in docker-compose.yml (`"5433:5432"`) and IDO_DATABASE_URL accordingly |
| Alembic `FAILED: Connection refused` | Postgres not up yet — wait for healthy: `docker compose ps` |

## What exists vs. what's next

Phase 1 = the full vertical slice (plan Section 3): webhook → dedupe → job →
fetch → ReviewerAgent v1 → gate G0 → poster → audit, plus `ido review-local`.
Phase 2 hardens trust: untrusted-content demarcation everywhere, G1 anchor
staleness, backoff module, `.ido.yml` per-repo config, kill switch.
