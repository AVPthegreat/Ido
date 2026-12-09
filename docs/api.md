# API surface (12 Nov 2026)

The full, always-current contract is the OpenAPI document the running API serves at `/docs` and
`/openapi.json`. This page is the map.

## Public, unauthenticated

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | process liveness, no I/O |
| GET | `/readyz` | Postgres + Redis readiness (503 on failure). Public, so only the status and, for a failed check, the exception type (`down: ConnectionError`); the setup is `ido check-config`'s and the error messages are in the API log |
| POST | `/api/webhooks/github` (also `/api/v1/webhooks/github`) | GitHub webhooks, HMAC-verified on the raw body |
| POST | `/api/webhooks/errors/{key_id}` | production errors (off by default): signed with that repository's own key, timestamped, the repository comes from the key ([prodfix.md](prodfix.md)) |
| GET | `/api/eval/bench/latest` | the newest **measured** benchmark summary per configuration (`eval/results/bench/latest.json`); 404 before any run; fake-provider runs never appear |
| GET | `/api/eval/real/summary` | the real-world benchmark (real_v1: 87 real pull requests from 52 open-source projects): headline numbers per run from `eval/results/real/summary.json`; 404 before any run |
| GET | `/api/v1/concepts`, `/api/v1/concepts/{id}` | teaching mode's concept glossary (static teaching text, linked from PR comments) |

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
   and `/ido review` (a full review, forced past the per-PR limits for repository writers only).
5. `installation` / `installation_repositories`: register or deactivate repositories; every verified
   delivery stamps the installation's `last_event_at`. `ping`: `200 {"status":"pong"}`.

### Dashboard sign-in (`/api/v1/auth`)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/v1/auth/methods` | none | `{"apiKey": true, "github": bool, "githubStartUrl": ...}`; the dashboard hides the GitHub button when `github` is false |
| GET | `/api/v1/auth/github/start?binding=<S256 of a tab verifier>` | none | new single-use state + PKCE, HttpOnly browser cookie, 302 to GitHub. 404 when GitHub sign-in is not configured |
| GET | `/api/v1/auth/github/callback` | none (state + cookie) | GitHub returns here; 302 to the dashboard with `#/oauth?code=<one-time code>` or `#/signin?oauth_error=<reason>` (`denied`, `invalid`, `github_failed`, `not_allowed`, `not_linked`, `account_mismatch`). 404 when not configured |
| POST | `/api/v1/auth/github/exchange` | one-time code + tab verifier | `{"code", "verifier"}` -> `{"token", "expiresAt", "login", "role"}`: a session API key (default 8 h). 401 for an unknown, used or expired code. 404 when not configured |
| POST | `/api/v1/auth/sign-out` | any key | revokes the calling key if it is a GitHub session key (`{"revoked": true}`); a pasted API key is left alone |

Details and threat model: [security.md](security.md) section 6; settings:
[configuration.md](configuration.md#server-setting-sign-in-with-github).

### Teams, plans and billing (`/api/v1/teams`, `/api/v1/billing`)

Self-serve teams ([billing.md](billing.md)). A team is visible only to its members (anything else:
404). Writes need the team's `admin` role (else 403) and a key with the `resolve` scope.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/teams` | the caller's teams (`id`, `name`, `role`, `status`) and whether self-serve is on |
| GET | `/api/v1/teams/{id}` | onboarding checklist, plan and usage (`paused`, `banner`), members, invites (admins only), repositories with `covered`, billing config |
| POST | `/api/v1/teams/{id}/invites` | `{"login", "role": "member"|"student"|"instructor"|"admin"}` (default member): invite a GitHub account (bound to its numeric id); 422 for an unknown account, 409 if already a member |
| POST | `/api/v1/teams/{id}/invites/{inviteId}/revoke` | revoke an open invite |
| POST | `/api/v1/teams/{id}/members/{userId}/remove` | remove a member (409 for the last admin) |
| POST | `/api/v1/teams/{id}/members/{userId}/role` | `{"role"}` |
| POST | `/api/v1/teams/{id}/covered-repositories` | `{"repositoryIds": [...]}`: which repositories a limited plan covers |
| POST | `/api/v1/teams/{id}/billing/checkout` | `{"currency": "INR"|"USD", "seats"}` -> `{"url", "provider", "testMode"}` (hosted checkout). 409 if already subscribed, 503 `BILLING_OFF` when not configured |
| POST | `/api/v1/teams/{id}/billing/seats` | `{"seats"}`: asks the provider; applied when its webhook arrives |
| POST | `/api/v1/teams/{id}/billing/cancel` | cancel at the end of the paid period |
| POST | `/api/v1/teams/{id}/billing/resume` | keep a subscription set to end: Stripe un-cancels; Razorpay returns `url` for a new one starting at the period end |
| POST | `/api/v1/teams/{id}/invites/{inviteId}/confirm` | bring back a former member after a reinstall |
| GET | `/api/v1/billing/refunds` | operators only (REPO_ADMIN, all repositories): refunds owed |
| POST | `/api/v1/billing/refunds/{id}/handled` | operators only: `{"note"}` marks a refund issued |
| GET | `/api/v1/billing/config` | `{"configured", "live", "providers": [{"name", "currency", "state"}], "plans": [...]}` |
| POST | `/api/v1/webhooks/billing/razorpay` | Razorpay webhook (`X-Razorpay-Signature`, `X-Razorpay-Event-Id`); 401 bad signature, 400 stale/invalid, 404 when Razorpay is off |
| POST | `/api/v1/webhooks/billing/stripe` | Stripe webhook (`Stripe-Signature`, 5-minute tolerance); same answers |

Webhook answers: `200 {"status": "applied" | "duplicate" | "stale" | "ignored"}`; `409 {"status": "unknown_subscription"}` only for a recent event carrying Ido's own team id (not stored; the provider retries).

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
| GET | `/api/v1/stats/acceptance?days=30` | read | what happened to every finding posted inline in the window (by the day it was posted, `days` 1-365): counts of `accepted`, `fixed`, `dismissed`, `rejected`, `ignored`, `open`, the acceptance rate ((accepted + fixed) / decided) and dismissal rate, per repository, category, severity and agent (security / logic / quality agent, or the static tool exactly as the finding's provenance names it: `semgrep`, `codeql`, `static`), and the 20 latest outcomes with their reason. Scoped like `/stats/spend`: a key limited to some repositories sees only their findings and reasons. Rules: [Acceptance tracking](#acceptance-tracking) |
| GET | `/api/v1/stats/trust?days=30` | read | the Trust page (`days` 1-365): findings posted, serious ones by proof outcome (proven, not proven, error, skipped by reason, not attempted) and proof precision over human verdicts; clean-PR silence and "nothing found" reviews; review spend (total, median per AI review) and p50/p90 time to first comment; money/data guard level per pull request. Scoped like `/stats/spend`. Every definition and query: [trust.md](trust.md) |
| GET | `/api/v1/teaching/overview?days=90&installationId=&repository=&batch=` | read | teaching mode's faculty view: per student (PR author) in teaching-mode repositories, findings by concept, repeat concepts (2+ PRs), acted-on rate and its trend between the window's halves; `topRepeats` (concepts ranked by students repeating them, with logins, at most 50 per concept plus a `moreLogins` count); `timeline` (one entry per UTC week: findings, repeats, PRs, students, top concepts); filter choices. Scoped like `/stats/acceptance`; a key without `resolve` sees only its own PRs (`scope: "self"`). [teaching.md](teaching.md) |
| GET | `/api/v1/teaching/overview/export` | read | the same as CSV, one row per student and concept |
| GET | `/api/v1/metrics/summary`, `/api/v1/metrics/benchmark` | read | deprecated aliases of the two `/stats` paths (ad blockers block URLs containing "metrics", so the dashboard does not use them) |

A finding's `source` (provenance) is `{kind: "agent" | "tool", name, agentType, model, promptVersion,
toolVersion, ruleId, pipeline, cwe, contributors, mergedInto}`. `contributors` lists every source after
static/LLM fusion (for example `["Semgrep (ido.python.sql-injection.string-built-query, CWE-89)",
"Security agent"]`); `mergedInto` marks an agent finding that was folded into a static finding.

A finding's `proof` is `null` unless [proof-carrying findings](proof.md) ran on it; then it is
`{status: "proven" | "not_proven" | "error" | "skipped", reason, language, testFile, testCode,
command, expectedException, headSha, runner: {backend, isolation, returncode, timedOut, durationS,
output}}`. `command` is the one line that reproduces the bug from the repository root.

## Acceptance tracking

Every finding Ido posts inline gets one outcome (`src/ido/outcomes.py`, table `finding_outcomes`, migration
`outcomes_0001`). No model is called to track any of it.

| Outcome | Rule |
|---|---|
| `accepted` | a human marked it `RESOLVED` (API, dashboard or `/ido resolve`) |
| `dismissed` | a human marked it `DISMISSED`, with a reason |
| `rejected` | a human marked it `FALSE_POSITIVE`, with a reason |
| `fixed` | after a later push whose review really ran and posted (not skipped, failed or degraded to static-only/partial), the flagged code (`line_start`..`line_end`, first 40 lines, read at the commit the finding was posted on) no longer appears in the file at the new head commit, AND that review did not report the finding again (`repeat_of_open`). Code is compared as a formatting-free stream (comments dropped by file extension: `#` Python/shell/YAML, `//` and `/* */` C-like, `--` SQL/Lua, `<!-- -->` markup, none for unknown types; all whitespace removed, quotes unified, commas and semicolons dropped), so a reformat is never a fix |
| `ignored` | the `pull_request` `closed` webhook arrived (merged or not, kept as evidence) while the finding was not fixed |
| `open` | none of the above |

Precedence: a human decision always wins; then `fixed` / `ignored`; otherwise `open`. `REOPENED` falls back
to what Ido observed. Details that keep "fixed" honest:
- Files are read by commit SHA, so a force push or rebase is judged on the code really at the new head.
  Code that comes back or a finding reported again turns `fixed` back into `open` (or `ignored` once the
  PR is closed, read from the locked PR row, never from a stale copy); `reopened` turns `ignored` back
  into `open`.
- Moved code is still present (not a fix). A file missing at the new head is `fixed` only if GitHub's
  compare of the two commits succeeds and lists it as `removed`; a `renamed` file is followed; a failed
  compare, a file not listed (added then renamed inside the PR, very large PRs) is unknown.
- Flagged code shorter than 8 characters once normalised (a lone `}`, a comment) is not tracked: only a
  human can close such a finding. Any read error, an empty answer (file too large for the contents API) or
  the budget of 40 GitHub calls per push (file reads and compares) changes nothing.
- Findings posted before this release have no row (read as `open`); their flagged lines are captured at
  the next push of their PR. Their PR's past closes are not replayed.
- Every GitHub call happens before anything is written; the write step then locks the PR row and the
  outcome rows (the close webhook takes the same locks in the same order) and is short.
- Cost: after each review job, at most 40 GitHub calls; a `closed` / `reopened` webhook is database work
  only. `GET /stats/acceptance` is one GROUP BY plus one `LIMIT 20` query.

## Operator endpoints (`IDO_ADMIN_TOKEN` bearer; keep them off the public internet)

| Method | Path | Purpose |
|---|---|---|
| GET | `/metrics` | Prometheus metrics (public only if `IDO_METRICS_PUBLIC=true`; Caddy blocks it at the edge anyway) |
| GET | `/api/admin/spend` | LLM spend today and this month against the caps, per model and role, recent reviews |
| POST | `/api/admin/reviews` | manual review trigger `{repo, pr_number}` |
| GET | `/api/admin/jobs/{id}`, `/api/admin/reviews/{id}` | job and review detail with every finding and gate result |
| GET | `/api/admin/audit` | audit query (`action`, `entity_type`, `entity_id`, `actor`, `job_id`, `limit`) |
| GET, POST | `/api/admin/fixes/{id}`, `/api/admin/fixes/{id}/regenerate-preview` | fix-flow status and preview rebuild |
| GET, POST | `/api/admin/prodfix/kill-switch` | live auto-merge kill switch `{engaged, repository?, reason}` (global or one repository) |
| POST | `/api/admin/prodfix/keys/rotate` | new webhook key for `{repository, grace_minutes}`; the secret is in this answer only |

Every response carries `X-Request-ID` (accepted from the caller or generated).
