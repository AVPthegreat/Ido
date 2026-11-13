# Lane `core`: LLM layer, model routing, cost caps, evidence gate, operations

Branch `ido/core`. Scope from the project document: TR-003 (async review jobs), TR-005 (multi-agent
LLM review layer, including "Model Routing per Agent"), TR-007 (evidence-grounded comments), TR-010
(health/metrics endpoints), the BRD constraint "LLM API rate limits / cost" (BR-009 in the lane brief),
and the NFRs (reliability, auditability, secrets outside code, cost).

## What was built

| Area | What exists now | Spec section |
|---|---|---|
| LLM layer on LiteLLM | `ido.llm.client.LiteLLMClient` calls `litellm.completion` (pinned `litellm==1.108.7` in `pyproject.toml` and `uv.lock`). It replaces the hand-written OpenAI-compatible HTTP client; the old name is kept as an alias. Per-call timeout, retries with exponential backoff plus jitter on 429, 5xx, timeouts and connection errors, no retry on auth or bad-request errors, and one optional fallback model. Output is strict pydantic: one repair re-ask with the validation errors, then graceful degradation to an empty result marked `degraded`. A disk cache keyed by model, schema and prompt makes test and eval runs free and repeatable | TRD "LLM orchestration: LiteLLM", Design Patterns "Adapter pattern ... via LiteLLM", Guardrails "Schema validation on every agent output" |
| Model routing per agent | `ido.llm.router`. Security agent and G2 verifier use `anthropic/claude-sonnet-5-5` (deeper reasoning). Triage, logic agent, quality agent and judge use `anthropic/claude-haiku-5-5`. Ido's six specialists map onto the TRD's three agents: security goes to the security agent; correctness and concurrency to the logic agent; performance, tests and style to the quality agent. Every role is set by an env var (`IDO_LLM_MODEL_<ROLE>`). Claude 3.5 models are retired, so the defaults are their current successors. Cheap agents run at reasoning effort `low`, deep ones at `medium`. Temperature is sent only to models that accept sampling parameters | TR-005 "Model Routing per Agent", Cost Optimization "smaller models for initial triage" |
| Enforced cost caps | `ido.llm.budget`. Caps: `IDO_MAX_USD_PER_RUN` ($0.50 per review), `IDO_MAX_TOKENS_PER_RUN` (250k), `IDO_MAX_USD_PER_DAY` ($2), `IDO_MAX_USD_PER_MONTH` ($15), `IDO_MAX_USD_PER_INSTALLATION_DAY` ($1). Every agent client is wrapped in `BudgetedClient`. Before a call it checks the worst case: estimated prompt tokens plus the full output budget. Cost is `prompt × input rate + completion × output rate`, using LiteLLM's price map, then `IDO_LLM_PRICE_OVERRIDES`, then a deliberately high fallback rate for unknown models. Each call is written to the new `llm_spend` table, so day and month caps hold across workers. When a cap is hit, no further LLM stage runs, the PR summary says "degraded to static analysis only" and names the cap, and a `budget_exceeded` audit event is written | Cost Analysis "GenAI Formula", LLM Cost/Rate-Limit Constraint, NFR "Cost" |
| Multi-agent pipeline as default | `IDO_PIPELINE=multi` is the default: triage, then the specialists in parallel, each on its routed model, then G0, the G2 verifier and the judge. `single` stays as the A/B baseline | TR-005, HLD data flow steps 5–7 |
| Offline demo | `ido demo` (`make demo`) builds a throwaway repo from a shipped diff with planted bugs: SQL injection, shell injection, a hard-coded key and an off-by-one. It runs the real pipeline, single or multi, with canned answers for each stage. One planted finding quotes code that is not in the diff, and the G0 evidence check rejects it. `ido review-local --fake` uses the same answers. The output is labelled as canned | Deliverables (demo), Viva "How do you prevent hallucinated findings?" |
| `review-local` second-run crash | The local installation, repository and PR rows are reused across runs (get-or-create) | — |
| G0 evidence check | New `evidence_in_hunk` gate check (`ido.verify.evidence`). Every quoted evidence string must appear in the file's changed hunks. Whitespace is normalised, multi-line quotes work, quotes copied with diff markers work, and `...` splits a quote into ordered fragments. At least one non-trivial quote is required. A failing finding is rejected as "hallucinated evidence" and its `gate_checks` row lists the missing quotes | Guardrails "Line-number/evidence verification against the actual diff", Risk "LLM hallucinated findings" |
| Health and metrics | `/healthz`, `/readyz` (now also reports whether an LLM is configured), Prometheus `/metrics` and `/api/admin/spend`. `/metrics` covers API latency histograms and requests by route and status, jobs by status, findings by gate status, the confidence histogram, LLM calls, tokens, latency and cost by role and model, average cost per review, day and month spend against the caps, budget-degraded reviews, and queue depth. `/metrics` and `/api/admin/spend` need the admin bearer token unless `IDO_METRICS_PUBLIC=true` | TR-010, Observability "Metrics" |
| Reliability | A configuration error (for example, no API key) marks the job `dead` at once with a `job_config_error` audit event, instead of retrying three times | NFR "failed review jobs must be retryable" (only the ones that can succeed) |
| Production Docker | Pinned `uv:0.13.8` builder. The image includes `alembic/` and `git` (the fix flow's `git apply` needs it). The compose file has a one-shot `migrate` job (`alembic upgrade heads`), `api` (bound to 127.0.0.1), a `worker` on `review,fix`, and Postgres and Redis with no published ports. `env_file` is required (`IDO_ENV_FILE` can point elsewhere). `docker-compose.dev.yml` exposes the databases on loopback for local development. `.env.example` is rewritten with no secrets. Nothing was deployed | TRD "Deployment Architecture", NFR "Secrets stored outside source code" |
| Cleanup | Removed `tmp_dbg.db` and the empty `Dockerfile.api`; `*.db`, `*.sqlite3` and `.ido/` are now git-ignored. Fixed a test-fixture bug that gave every test a non-empty `IDO_LLM_API_KEY` | — |

Migration: `alembic/versions/core_0001_llm_spend.py`, revision `core_0001`, `down_revision = "0005"` (the
main head). It is independent of other lanes; the integrator chains the revisions.

## Test evidence (12 Nov 2026)

- `pytest`: **263 passed** (213 at the start; 5 old HTTP-client tests rewritten against LiteLLM). New
  tests cover: client behaviour on LiteLLM's real response objects (`mock_response`, no network: repair,
  degradation, 429 retry, exponential backoff, no auth retry, fallback model, cost from the price map,
  overrides, unknown-model fallback rate, no sampling parameters on Claude 5.x); routing; each cap; the
  ledger; degradation in the single and multi pipelines; cost recorded on the job; the config-error dead
  path; the evidence check; the demo (single and multi); `review-local` run twice; multi as the default;
  `/metrics`; `/api/admin/spend`; `/readyz`.
- `ruff format --check`, `ruff check` and `mypy` (76 files): clean.
- The wire request was checked against a local HTTP stub of the Messages API. LiteLLM sends
  `POST /v1/messages` with `x-api-key`, `max_tokens`, `thinking: {type: adaptive}`,
  `output_config.effort` (low or medium) and no temperature. Cost for 1,200 input and 80 output tokens:
  Haiku 5.5 $0.000160, Sonnet 5.5 $0.003200 (matches the price table).
- Docker smoke test in throwaway containers (`ido-core-stack-*`):
  - The image builds, and `migrate` applies 0001 to `core_0001` on Postgres 16.
  - `/healthz` returns ok; `/readyz` reports `postgres` and `redis` ok.
  - `/metrics` returns 401 without a token and 200 with one.
  - `/api/admin/spend` returns its JSON report.
  - The worker listens on `review,fix`.
  - A queued job without an API key goes `dead` on attempt 1 with a clear configuration error.
  - `ido demo` runs inside the container.
  - `alembic downgrade 0005` followed by `alembic upgrade heads` works.
  - Postgres and Redis publish no host ports.

## Limitations

- **No real model has been called.** No `IDO_LLM_API_KEY` was available. The real path was checked only
  against a local stub. The first real run should be small, with the caps at their defaults.
- The canned demo shows how the pipeline works. It does not measure review quality. Real precision,
  recall and F1 must come from the eval lane with a real key.
- The eval harness still passes one client to `run_pipeline`. To evaluate with per-agent routing, it
  should pass `router=build_router()` (the parameter exists).
- Token estimates before a call are about 4 characters per token, and the projection assumes the full
  output budget. This is conservative, so near a cap a call can be refused that would have fit. Haiku
  5.5's higher rate above 100k prompt tokens is not modelled; prompts are far smaller than that.
- "Static analysis only" currently means no further LLM findings. The Semgrep findings that should fill
  that review come from the static-analysis lane.
- The HTTP metrics are per API process. The database metrics are global. Static-analysis run time and
  the human dismissal rate are left for the lanes that own those tables.
- The image is about 920 MB, mostly LiteLLM's dependencies.

## Integration update (12 Nov 2026, branch `ido/integration`)

- Migration chain: `0005 -> core_0001 -> static_0001 -> human_0001` (one line).
- The limitation "static analysis only means no further LLM findings" is closed: with the static lane
  merged, a budget stop, an LLM outage (spec TEST-010, `LLMError` after retries and the fallback) and
  an oversized diff (over 1,000 lines or 20 files) all post the Semgrep/CodeQL findings with a labelled
  note (`src/ido/review/degrade.py`). One specialist down gives a "partial" review. `IDO_STATIC_ONLY`
  runs without any LLM (`NoLLM`, no key needed).
- The eval harnesses use the per-agent router: `ido eval run --llm real` builds `build_router()`
  (each role on its model) and `ido eval tiny` too.
- A missing GitHub App id or key file is now a `ConfigurationError` (job dead at once), found in the
  compose smoke test.
- The Docker image runs as uid/gid 10001 and has Semgrep on `PATH`.
