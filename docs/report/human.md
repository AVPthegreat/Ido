# Lane `human`: human resolution, versioned API, dashboard

## What was built
- **Human resolution workflow** (BR-007, TR-008, US-006). `src/ido/resolution/service.py` `apply_resolution` is the only way a finding's human status changes: OPEN -> RESOLVED / DISMISSED / FALSE_POSITIVE, any closed status -> REOPENED. A reason (3-1000 chars) is mandatory for every action; invalid transitions are refused (409); gate-rejected findings are not actionable (422). Each decision appends one `resolutions` row and one `audit_events` row in the same transaction. DISMISSED / FALSE_POSITIVE write a `learnings` row (`source="human"`), so the existing learnings suppression drops the same claim on the next push; REOPENED removes it.
- **PR comment commands**: `/ido resolve|dismiss|false-positive|fp|reopen F-XXXXX <reason>` (`src/ido/resolution/commands.py`). Only GitHub `admin/maintain/write` users may use them (the PR author alone may not silence a finding on their own PR); bot comments are ignored; replies are sanitised and never echo a runnable command.
- **Audit immutability** (BR-008, TR-009): Postgres triggers refuse UPDATE/DELETE on `audit_events` and `resolutions`; an ORM `before_flush` guard enforces the same rule on any database.
- **Versioned REST API `/api/v1`** (TR-001, API Specification): every spec endpoint (install-callback, repositories, pull-requests, pull-requests/:id, webhooks/github, findings, agent-findings, reanalyze, findings/:id/resolve) plus `/me`, `/jobs/:id`, `/findings` search, finding history, PR audit trail, `/audit-events`, `/stats/summary`, `/stats/benchmark` (formerly `/metrics/...`, kept as aliases). Spec error format `{"error":{"code","message","requestId"}}` with the spec's status codes; `page`/`perPage` pagination; OpenAPI at `/docs` and `/openapi.json`.
- **API security** (API Security section, RBAC): API keys `ido_<prefix>_<secret>` stored as SHA-256 (plaintext shown once), roles REPO_ADMIN / REVIEWER / VIEWER mapped to scopes read / resolve / admin, per-user repository allowlist (resources outside it answer 404), per-key and per-IP-failure rate limits (429 + Retry-After), body cap (413), secure headers, CORS allowlist, `Cache-Control: no-store`.
- **Installation status** (US-001): `installation` / `installation_repositories` webhooks register and deactivate repositories; every verified delivery stamps `installations.last_event_at` ("webhook confirmed active"); `install-callback` registers only what GitHub confirms for the installation id.
- **Job status** (US-002) and **provenance + explanation** (US-003, US-005): each finding carries source (agent or static tool, agent type security/logic/quality, model, prompt version, rule id), explanation, evidence quotes, verifier verdict, static signals, suggested fix and all gate checks. The PR's state maps to the spec's Product States.
- **Dashboard** (`IDO-FE`, React 19 + Vite 8 + Tailwind 4 + TypeScript): sign-in with an API key, repositories with installation status and summary metrics, PR list (search, repository filter), PR detail (findings grouped by severity or agent/tool, status filter, gate-rejected toggle, resolve dialog with mandatory reason, decision history, review jobs, audit trail, re-run), global audit trail, benchmark page. Loading, empty, error (with request id) states everywhere; keyboard and screen-reader friendly; severity shown by icon + word, not colour alone; phone and desktop layouts, light and dark. The hot-linked video and third-party font were removed.
- `ido users create|list`, `ido keys create|list|revoke`, `ido demo-seed` (labelled demo dataset: `ido-demo/*`, `demo: true`, never re-analysed; no benchmark numbers seeded).

## Evidence
- Backend: `pytest` 287 passed (213 existing + 74 new); `ruff check`, `ruff format --check`, `mypy` clean.
- Migration `human_0001` on Postgres 16: upgrade, downgrade to 0005, upgrade again; trigger refuses `UPDATE audit_events` and `DELETE FROM resolutions`.
- Live API on Postgres: list/resolve/409/401/CORS smoke run; 19 `/api/v1` paths in OpenAPI.
- Frontend: `vitest` 13 passed; `tsc -b && vite build` clean; browser run against the live API at 1280 px and 390 px, no console errors, no horizontal scroll.

## Limitations
- Dashboard sign-in uses API keys, not GitHub OAuth (the spec's preferred login); OAuth needs a registered OAuth app.
- Rate limits are in-process (correct for one API container; several replicas need a Redis window).
- Learnings suppression runs in the multi pipeline only (existing behaviour); the single pipeline does not consult learnings.
- No diff view: the PR page shows evidence lines and the hunk header, not the full diff.
- Static-tool provenance is read from `evidence.source` or a `source`/`tool` attribute; it will show once the `static` lane records it.

## Integration update (12 Nov 2026, branch `ido/integration`)

- `human_0001` now chains after `static_0001` (one migration line).
- Learnings suppression runs in the single pipeline too, and in both pipelines it also covers static
  findings, so a Semgrep result a reviewer dismissed is not re-posted.
- Static provenance shows in the API and the dashboard: `source` now also carries `cwe`,
  `contributors` (e.g. "Semgrep (rule, CWE-89)" + "Security agent") and `mergedInto`.
- `performance` findings map to the quality agent in the API (same mapping as the model router).
- The Benchmark page also shows the measured bench_v1 summary (`GET /api/eval/bench/latest`).
