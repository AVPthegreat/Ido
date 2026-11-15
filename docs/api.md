# API surface (12 Nov 2026)

The full, always-current contract is the OpenAPI document the running API serves at `/docs` and
`/openapi.json`. This page is the map.

## Public, unauthenticated

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | process liveness, no I/O |
| GET | `/readyz` | Postgres + Redis readiness (503 on failure), whether an LLM is configured, the pipeline |
| POST | `/api/webhooks/github` (also `/api/v1/webhooks/github`) | GitHub webhooks, HMAC-verified on the raw body |
| GET | `/api/eval/bench/latest` | the newest **measured** benchmark summary per configuration (`eval/results/bench/latest.json`); 404 before any run; fake-provider runs never appear |
| GET | `/api/eval/real/summary` | the real-world benchmark (real_v1: 87 real pull requests from 52 open-source projects): headline numbers per run from `eval/results/real/summary.json`; 404 before any run |

### Webhook behaviour

1. `X-Hub-Signature-256` is verified over the raw request bytes (HMAC-SHA256, constant-time). No
   secret configured: 503 (fail closed). Bad signature: 401.
2. The delivery id (`X-GitHub-Delivery`) is deduplicated: a replay returns `200 {"status":"duplicate"}`.
3. `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`): upsert the installation,
   repository and PR, create a `review_jobs` row and enqueue it in the same transaction; drafts wait.
   Answer: `202 {"status":"enqueued","job_id":...}`.
   On a push to a PR Ido already reviewed, the worker reviews only the hunks changed since the
   last reviewed commit, debounces rapid pushes and applies the per-PR re-review limits (see
   `docs/configuration.md`, "Re-review on push").
4. `issue_comment`: `/ido resolve|dismiss|false-positive|fp|reopen F-XXXXX <reason>` (human
   resolution), the fix flow (`/ido fix F-XXXXX`, `/ido approve FX-XXXXX`, `/ido reject FX-XXXXX`)
   and `/ido review` (a full review; forced past the per-PR limits for the PR author and writers).
5. `installation` / `installation_repositories`: register or deactivate repositories; every verified
   delivery stamps the installation's `last_event_at`. `ping`: `200 {"status":"pong"}`.

## `/api/v1` (the spec's versioned API; API key + role)

Authentication: `Authorization: Bearer ido_<prefix>_<secret>` (create with `ido users create` and
`ido keys create`). Roles: VIEWER (`read`), REVIEWER (`read`, `resolve`), REPO_ADMIN (`read`,
`resolve`, `admin`). A user may be limited to a repository allowlist; anything outside it answers 404.
Errors use the spec's format `{"error": {"code", "message", "requestId"}}` with 400 / 401 / 403 /
404 / 409 / 413 / 422 / 429 / 500 / 503. Lists take `page` and `perPage`.

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/api/v1/me` | read | the caller, role and scopes |
| POST | `/api/v1/repositories/install-callback` | admin | register the repositories GitHub confirms for an installation id |
| GET | `/api/v1/repositories`, `/api/v1/repositories/{id}` | read | repositories with installation status and summary counts |
| GET | `/api/v1/pull-requests` | read | tracked PRs, search and filters |
| GET | `/api/v1/pull-requests/{id}` | read | PR detail, review status (the spec's product states), jobs |
| GET | `/api/v1/pull-requests/{id}/findings` | read | aggregated findings (status and severity filters, `includeRejected`) with provenance, explanation, evidence and gate checks |
| GET | `/api/v1/pull-requests/{id}/agent-findings` | read | raw per-agent findings before aggregation |
| GET | `/api/v1/pull-requests/{id}/audit` | read | the PR's audit trail |
| POST | `/api/v1/pull-requests/{id}/reanalyze` | resolve | re-run the review (409 while one is queued or running) |
| GET | `/api/v1/findings`, `/api/v1/findings/{id}` | read | finding search and detail |
| POST | `/api/v1/findings/{id}/resolve` | resolve | `{"resolution": "RESOLVED" / "DISMISSED" / "FALSE_POSITIVE" / "REOPENED", "reason": "..."}` (reason mandatory) |
| GET | `/api/v1/findings/{id}/resolutions` | read | the finding's decision history |
| GET | `/api/v1/jobs/{id}` | read | job status, attempts, timings |
| GET | `/api/v1/audit-events` | read | the audit trail, with filters |
| GET | `/api/v1/stats/summary` | read | counts by status, severity, category and source; dismissal rate per category |
| GET | `/api/v1/stats/benchmark` | read | tiny-harness eval runs stored in the database |
| GET | `/api/v1/stats/spend?days=30` | read | LLM spend per UTC day, per repository (reviews and one-click fixes), per agent role and model; average/median/max review cost; `reviews.savedUsd` (estimated cost saved by incremental re-review and skipped pushes); today and this month against the caps (`days` 1-90). A key limited to some repositories sees only their spend; caps, organisation totals and unattributed spend are `null` for it |
| GET | `/api/v1/metrics/summary`, `/api/v1/metrics/benchmark` | read | deprecated aliases of the two `/stats` paths (ad blockers block URLs containing "metrics", so the dashboard does not use them) |

A finding's `source` (provenance) is `{kind: "agent" | "tool", name, agentType, model, promptVersion,
toolVersion, ruleId, pipeline, cwe, contributors, mergedInto}`. `contributors` lists every source after
static/LLM fusion (for example `["Semgrep (ido.python.sql-injection.string-built-query, CWE-89)",
"Security agent"]`); `mergedInto` marks an agent finding that was folded into a static finding.

## Operator endpoints (`IDO_ADMIN_TOKEN` bearer; keep them off the public internet)

| Method | Path | Purpose |
|---|---|---|
| GET | `/metrics` | Prometheus metrics (public only if `IDO_METRICS_PUBLIC=true`; Caddy blocks it at the edge anyway) |
| GET | `/api/admin/spend` | LLM spend today and this month against the caps, per model and role, recent reviews |
| POST | `/api/admin/reviews` | manual review trigger `{repo, pr_number}` |
| GET | `/api/admin/jobs/{id}`, `/api/admin/reviews/{id}` | job and review detail with every finding and gate result |
| GET | `/api/admin/audit` | audit query (`action`, `entity_type`, `entity_id`, `actor`, `job_id`, `limit`) |
| GET, POST | `/api/admin/fixes/{id}`, `/api/admin/fixes/{id}/regenerate-preview` | fix-flow status and preview rebuild |

Every response carries `X-Request-ID` (accepted from the caller or generated).
