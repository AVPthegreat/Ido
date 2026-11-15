# Ido

**A multi-agent pull-request reviewer that combines static analysis with specialised LLM agents, and posts only findings it can ground in the diff.**

Ido is a GitHub App. When a pull request is opened or updated, it runs Semgrep (and optionally CodeQL) on the changed files, sends the diff and the static results to a triage agent and up to six specialist agents (grouped into the spec's security, logic and quality agents), checks every candidate finding against the diff, lets a second model try to refute it, merges duplicates across agents and tools, and posts a short review with inline comments. A human reviewer resolves or dismisses each finding with a reason, and every step is written to an append-only audit trail. Ido never approves or merges anything.

Team G66: Anant Vardhan Pandey and Pranjal Thange.

> **Status (12 Nov 2026).** Everything in the table below is built and tested offline (numbers in [Testing](#testing)).
> **Real-model results (13-14 Nov 2026):** on 407 real pull requests in 7 languages the single reviewer on Sonnet 5.5 scored F1 0.79 (recall 80%, precision 78%, 10% of clean PRs flagged) at about $0.012 per review; see [`docs/report/real_world_v2.md`](docs/report/real_world_v2.md).
> The offline demo uses canned model answers and says so on every page.

---

## Contents

- [Architecture](#architecture)
- [Tech stack (what the code really uses)](#tech-stack-what-the-code-really-uses)
- [Built vs the project specification](#built-vs-the-project-specification)
- [How to run it locally](#how-to-run-it-locally)
- [How to demo it](#how-to-demo-it)
- [How to deploy it](#how-to-deploy-it)
- [Evaluation](#evaluation)
- [Testing](#testing)
- [Limitations (honest)](#limitations-honest)
- [Repository map and further docs](#repository-map-and-further-docs)

## Architecture

```mermaid
flowchart LR
    GH[GitHub PR event] -->|HMAC-signed webhook| WH[FastAPI webhook receiver]
    WH -->|job row + enqueue, one transaction| Q[(Redis / RQ queue)]
    Q --> W[Worker]
    W -->|PR files at head| GHAPI[GitHub API]
    W --> SA[Static analysis<br/>Semgrep 1.180.0, CodeQL 2.27.3 opt-in]
    W --> CTX[Context builder<br/>diff budget, untrusted wrapping,<br/>optional MCP context server]
    SA -->|static block| CTX
    CTX --> TRI[Triage agent]
    TRI --> SPEC[Specialists in parallel<br/>security / logic / quality]
    SPEC --> G0[G0 gate<br/>file + hunk anchor, evidence in diff,<br/>confidence, duplicates]
    G0 --> FUS[Static/LLM fusion<br/>Deterministic Reconciliation Formula]
    SA --> FUS
    FUS --> LRN[Learnings<br/>verifier rejections + human dismissals]
    LRN --> G2[G2 skeptical verifier]
    G2 --> J[Judge<br/>rank, summary, comment budget]
    J --> POST[Poster<br/>sanitised review + inline comments]
    POST --> GHAPI
    W --> DB[(PostgreSQL 16<br/>findings, gate checks, static findings,<br/>resolutions, llm_spend, audit)]
    HUMAN[Reviewer] -->|/ido dismiss F-XXXXX reason<br/>or the dashboard| API[api v1 + RBAC]
    API --> DB
    DASH[React dashboard] --> API
    W --> MON[metrics, healthz, readyz]
```

The single-agent pipeline (`IDO_PIPELINE=single`) is the same flow with one reviewer agent in place of triage, specialists, verifier and judge; it is kept as the A/B baseline.

**When the LLM is not used.** Three conditions skip or stop the agents, and the PR summary says which one: the diff is over the spec's limit (1,000 changed lines or 20 files, lockfiles and vendored files not counted), a cost cap is reached, or the model is unavailable after retries and the fallback model. In all three cases the Semgrep/CodeQL findings are still posted ("static analysis only"). `IDO_STATIC_ONLY=true` runs a whole deployment without any LLM.

**What "grounded" means here.** A finding is posted only if: its file is in the diff; its lines are inside a changed hunk; every evidence quote it gives appears in the changed hunks (otherwise it is rejected as "hallucinated evidence"); its confidence is at least 0.55; it is not a near-duplicate of another finding; the verifier does not reject it; and it fits the comment budget (8 inline comments by default). Static-tool findings are authoritative: they keep their rule id and severity, and a matching LLM finding is folded into them as an explanation.

## Tech stack (what the code really uses)

| Layer | Used | Version (pinned in `uv.lock` / `package-lock.json`) |
|---|---|---|
| Language | Python | 3.12 (3.11+ supported) |
| API | FastAPI, Uvicorn | 0.142.2, 0.54.0 |
| Data | PostgreSQL, SQLAlchemy, Alembic, psycopg | 16, 2.1.3, 1.20.0, 3.3.6 |
| Queue | Redis, RQ | 7, 2.12.0 |
| LLM layer | LiteLLM (provider-agnostic); Anthropic Claude models by default | 1.108.7 |
| Default models | `anthropic/claude-sonnet-5-5` for the security agent and the verifier; `anthropic/claude-haiku-5-5` for triage, logic, quality and the judge. The spec names Claude 3.5 Sonnet/Haiku, which are retired; these are their current successors. Every role is one env var | |
| Static analysis | Semgrep (35 curated rules: Python, JS/TS, Java, Go, secrets); CodeQL (`security-extended`, Python and JS/TS, opt-in) | 1.180.0, 2.27.3 |
| Agent tooling | MCP server and client on the official Python SDK | `mcp` 2.3.0 |
| Baseline | PR-Agent (Qodo, open source), run as the external benchmark baseline in its own virtualenv | 0.49.0 |
| GitHub | Ido's own client: App JWT + installation tokens, REST, backoff (`httpx`, `pyjwt`) | 0.28.1, 2.15.1 |
| Dashboard | React, TypeScript, Vite, Tailwind CSS, lucide-react; tests with Vitest + Testing Library | 19.2.8, 7.0.2, 8.2.2, 4.3.3; Vitest 5.0.5 |
| Deployment | Docker Compose, Caddy (automatic HTTPS) | Caddy 2.10, uv 0.13.8 builder, Node 22.23 build stage |
| Quality gates | pytest, ruff (lint + format), mypy (strict), GitHub Actions | 9.1.1, 0.16.10, 2.4.0 |

**Not used, although the spec names them:** PR-Agent is *not* the git-integration base (a deliberate deviation from the spec's ADR-001: PR-Agent pins conflicting versions of pydantic, LiteLLM, Starlette and FastAPI, and Ido's own client already does HMAC webhooks, file fetches and backoff). PR-Agent is used as the external baseline instead. RAG is not built (the spec marks it optional). Dashboard sign-in uses API keys, not GitHub OAuth.

## Built vs the project specification

### The 10 MVP items

| # | MVP item (spec) | Status | Where / what is still missing |
|---|---|---|---|
| 1 | GitHub App installation and webhook handling | **Built, not yet live** | `api/routers/webhooks.py`: HMAC on the raw body (fails closed), delivery dedupe, enqueue in the same transaction, drafts ignored, `installation` / `installation_repositories` events register repositories, `POST /api/v1/repositories/install-callback`. Proven with signed fixture payloads through Caddy in the compose smoke test. No GitHub App has been registered yet (see `docs/DEPLOY.md`) |
| 2 | Diff parsing and file-context extraction | **Built** | `review/diffmodel.py` (hunk geometry, new-side lines), `review/context.py` (file and line budget, lockfile/vendored skips, untrusted wrapping, related-file context v1), optional MCP context (`mcp/`) |
| 3 | Static analysis integration (Semgrep, CodeQL) | **Built** | `static_analysis/`: Semgrep on by default with Ido's 35 rules (CWE/OWASP tagged); CodeQL opt-in (`IDO_CODEQL_ENABLED=true`) with dataflow paths as evidence. Results stored in `static_findings` with tool versions |
| 4 | Multi-agent LLM review (security, logic, quality) | **Built, not yet run on a real model** | `review/multi.py` (the default): triage, then specialists in parallel (security; correctness + concurrency = logic; performance + tests + style = quality), each on its own routed model (`llm/router.py`) |
| 5 | Finding aggregation and deduplication | **Built** | `verify/gate.py` (duplicate claims across agents), `static_analysis/fusion.py` (the spec's Deterministic Reconciliation Formula: same file, lines within ±2, same vulnerability class; the static severity and rule id win, the agent's narrative is appended), judge ranking + comment budget |
| 6 | Evidence-grounded, explainable inline comments | **Built** | G0 `anchor_in_hunk` + `evidence_in_hunk` (`verify/evidence.py`), the G2 verifier, a provenance line ("Found by Semgrep (rule, CWE-89) + Security agent"), sanitised comments (`github/sanitize.py`). Not yet posted to a real PR |
| 7 | Human review/resolve workflow | **Built** | `resolution/`: resolve / dismiss / false-positive / reopen with a mandatory reason, through `POST /api/v1/findings/{id}/resolve`, PR comments (`/ido dismiss F-XXXXX <reason>`, write access required) or the dashboard. Dismissals feed learnings, so the same claim is not re-posted |
| 8 | Audit trail of findings and resolutions | **Built** | `audit_events` at every pipeline step; `audit_events` and `resolutions` are append-only (Postgres triggers refuse UPDATE/DELETE); model, prompt and tool versions recorded per review and per finding |
| 9 | Basic review dashboard | **Built** | `IDO-FE/`: sign-in (API key), repositories, PR list with search, PR detail (findings by severity or agent/tool, provenance, evidence, gate checks, resolve dialog, history, audit, re-run), audit trail, benchmark. Loading/empty/error states, keyboard and screen-reader friendly, phone layout |
| 10 | Benchmark against a known-bug PR dataset | **Built; LLM numbers pending** | `eval/datasets/bench_v1` (45 original PR cases, 37 planted bugs, 9 clean PRs, tuning/held-out split), `ido eval run` with 6 configurations. Measured so far: the Semgrep-only and regex-signals baselines. The LLM configurations need the API key |

### Technical requirements TR-001 to TR-010

| ID | Requirement | Status | Where |
|---|---|---|---|
| TR-001 | Versioned REST APIs | Built | `/api/v1/*` (every spec endpoint plus search, history, audit, metrics), the spec's error format, OpenAPI at `/docs` |
| TR-002 | Signed webhook validation | Built | `api/routers/webhooks.py` (also mounted at `/api/v1/webhooks/github`) |
| TR-003 | Async review job processing | Built | RQ queues `review` and `fix`, retries with backoff for transient errors, configuration errors marked dead at once, job status API |
| TR-004 | Static analysis integration | Built | `static_analysis/` (above) |
| TR-005 | Multi-agent LLM review layer, model routing per agent | Built | `review/multi.py`, `review/specialists.py`, `llm/router.py`, `llm/client.py` (LiteLLM) |
| TR-006 | Finding deduplication/aggregation | Built | `verify/gate.py`, `static_analysis/fusion.py`, `review/judge.py` |
| TR-007 | Evidence-grounded PR comment generation | Built | `verify/evidence.py`, `review/poster.py` |
| TR-008 | Human resolution workflow | Built | `resolution/service.py`, `resolution/commands.py` |
| TR-009 | Immutable-style audit records | Built | migration `human_0001` triggers + an ORM guard |
| TR-010 | Health/metrics endpoints | Built | `/healthz`, `/readyz`, Prometheus `/metrics` (API latency, jobs, findings, confidence, LLM tokens/cost/latency, spend against the caps, queue depth), `/api/v1/stats/summary` (old `/api/v1/metrics/summary` kept as an alias) |

Also built beyond the MVP: enforced cost caps (per review, per day, per month, per installation; every LLM call written to `llm_spend`), prompt-injection wrapping and detection, a per-repository [`.ido.yml`](docs/configuration.md) (paths, severity threshold, comment budget, categories to skip), a global pause switch, and a safe one-click fix flow (`/ido fix` gives a validated patch preview; `/ido approve` opens a separate fix PR; Ido never pushes to the PR branch).

## How to run it locally

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/) 0.13.8, Docker, Node 22 for the dashboard, and Semgrep 1.180.0 on `PATH` (`uv tool install semgrep==1.180.0`) for the static layer.

```bash
uv sync --frozen
cp .env.example .env                       # fill POSTGRES_PASSWORD, IDO_ADMIN_TOKEN, ...
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres redis
uv run alembic upgrade head
uv run uvicorn ido.api.app:app --port 8000 # API
uv run python -m ido.queue.worker          # worker (queues review,fix)
cd IDO-FE && npm ci && npm run dev         # dashboard (Vite dev server)
```

Useful commands:

```bash
uv run ido demo --pipeline multi           # offline demo, no key, no network (see below)
uv run ido review-local --repo . --base main --head my-branch   # real pipeline on a local diff
uv run ido users --help && uv run ido keys --help               # API users (roles) and keys for the dashboard
uv run ido demo-seed                       # labelled demo data for the dashboard
uv run ido eval run --config static,signals                     # LLM-free benchmark (measured)
uv run ido mcp serve --help                # Ido's MCP context server
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy
```

The real model path is one env var away: set `IDO_LLM_API_KEY` (any LiteLLM provider; the default models are Anthropic's). The cost caps apply from the first call.

## How to demo it

- **Offline (no key, no network):** `uv run ido demo --pipeline multi` (and `--pipeline single`). It builds a throwaway repository with four planted bugs (SQL injection, shell injection, a hard-coded key, an off-by-one), runs the real pipeline with canned model answers, and prints the review. Semgrep finds three of the bugs, and the agents' findings on those lines are merged into the static comments; a planted finding that quotes code which is not in the diff is rejected as "hallucinated evidence". The model answers are canned and the output says so.
- **Live:** follow [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) (5 to 7 minutes: a sample repository, a PR with three planted bugs, inline comments, a dismissal with a reason, the audit trail and the benchmark page).

## How to deploy it

[`docs/DEPLOY.md`](docs/DEPLOY.md) is the runbook. In short: one Linux VM with Docker; secrets in `/etc/ido/ido.env` and `/etc/ido/keys/github-app.pem` (mode 600, outside the repository); then

```bash
docker compose --env-file /etc/ido/ido.env \
  -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
```

This starts `migrate` (Alembic), `api`, `worker` (queues `review,fix`), Postgres 16 and Redis 7 (no published ports) and `web` (Caddy with automatic HTTPS, serving the dashboard and proxying `/api`). The runbook covers creating the GitHub App (permissions, events, webhook URL), backups, updates and rollback.

## Evaluation

The benchmark (`ido eval run`) replays every case of `eval/datasets/bench_v1` through the real pipeline code and scores the posted comments against the ground truth. A comment counts as a true positive when it is in the bug's file within ±2 lines. Metrics: precision, recall, F1, false-positive rate on clean PRs, line grounding, evidence grounding, p50/p95 latency, tokens and cost per review, per split, per area and per agent.

| Configuration | What runs | Status |
|---|---|---|
| `static` | the pipeline in static-analysis-only mode (Semgrep with Ido's rules) | measured: precision 100%, recall 18.9% (7/37, all security), F1 0.32, FPR 0% |
| `signals` | the built-in regex signals only (a floor) | measured: precision 100%, recall 10.8%, F1 0.20 |
| `single` / `multi` / `multi-mcp` | the LLM pipelines, with the worker's per-agent model routing | **not measured yet (needs the key)** |
| `pragent` | PR-Agent 0.49 `/review` on the same cases | **not measured yet (needs the key)** |

The measured numbers, the method and the honest reading of them are in [`docs/report/FINAL_REPORT.md`](docs/report/FINAL_REPORT.md) section 8 and in `eval/results/bench/latest.json` (shown on the dashboard's Benchmark page). `--llm fake` runs only check the plumbing; their reports are marked "FAKE PROVIDER" and never reach `latest.json` or the dashboard. A real run stops at `--max-usd` (default $10), on top of the worker's cost caps.

## Testing

See [`docs/report/FINAL_REPORT.md`](docs/report/FINAL_REPORT.md) section 10 for the full evidence. On the integration branch (12 Nov 2026):

- `pytest` with Semgrep 1.180.0, CodeQL 2.27.3 and the PR-Agent 0.49 virtualenv installed: 438 passed, 0 skipped, 0 failed (213 tests before the November lanes). Without those tools the tests that need them skip.
- `ruff check`, `ruff format --check`, `mypy` (strict): clean.
- Dashboard: `vitest` 14 passed; `tsc -b && vite build` clean.
- Alembic: `upgrade head`, `downgrade base`, `upgrade head` on Postgres 16; `alembic check` reports no drift between the models and the migrations.
- A Docker Compose smoke test of the production stack (migrate, api, worker, Caddy serving the dashboard, health, metrics, a signed webhook, the offline demo in the container).

CI (`.github/workflows/ci.yml`) runs format, lint, mypy and pytest with Semgrep installed (the CodeQL tests are skipped in CI), plus the dashboard's tests and build.

## Limitations (honest)

- **No real-model results yet.** Precision, recall and F1 for the LLM configurations, latency against the 60-second SLA and the real cost per PR are unknown until the benchmark is run with a key.
- **Not yet live.** No GitHub App is registered, so nothing has been posted to a real pull request.
- The benchmark dataset is 45 cases written by the team (small, self-contained files); one bug is about 2.7 points of recall. Real PRs are harder.
- CodeQL covers Python and JS/TS only, sees only the changed files, and is off by default because it can exceed the 30-second static SLA.
- MCP is used by the orchestrator to gather context (off by default); the agents do not call tools in a free loop.
- Dashboard sign-in uses API keys, not GitHub OAuth; API rate limits are per process.
- The PR-Agent base layer (spec ADR-001) was replaced by Ido's own GitHub client; PR-Agent is the external baseline instead.

> This is a student review-support prototype. It must not be relied upon as the sole gate for merging code; a human reviewer stays responsible for every merge.

## Repository map and further docs

| Path | Contents |
|---|---|
| `src/ido/api` | FastAPI app, webhooks, `/api/v1`, admin, metrics, security middleware |
| `src/ido/review` | pipelines (single, multi), context, agents, judge, poster, degradation |
| `src/ido/verify` | G0 gate, evidence check, G2 verifier, G3 signals, learnings |
| `src/ido/static_analysis` | Semgrep, CodeQL, SARIF, fusion, stage, rules |
| `src/ido/llm` | LiteLLM client, router, budget/caps, prompts |
| `src/ido/resolution` | human resolution service and PR commands |
| `src/ido/bench`, `eval/` | benchmark runner, datasets, results |
| `src/ido/mcp` | MCP server and client |
| `IDO-FE/` | dashboard |
| `deploy/`, `infra/docker/` | production compose overlay, Caddy, images |

- [`docs/report/FINAL_REPORT.md`](docs/report/FINAL_REPORT.md): the project report (problem, architecture, database, API, agents, static analysis, evaluation, security, testing, limitations, future work).
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md), [`docs/VIVA_PREP.md`](docs/VIVA_PREP.md), [`docs/DEPLOY.md`](docs/DEPLOY.md), [`docs/api.md`](docs/api.md), [`docs/mcp.md`](docs/mcp.md), [`docs/security.md`](docs/security.md).
- Lane reports: [`docs/report/core.md`](docs/report/core.md), [`static.md`](docs/report/static.md), [`human.md`](docs/report/human.md), [`bench.md`](docs/report/bench.md).
- `docs/DEVELOPMENT_PLAN.md` is the October plan; where it disagrees with the project specification, the specification wins.
