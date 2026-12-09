# Break report: red team and reliability audit (9 Dec 2026)

Branch `ido/break`. The goal was to break Ido `main` from end to end, the way a hostile technical judge
or an attacker would. Everything ran on the dev machine: fake/canned LLM, fake GitHub, sqlite, and the
real local proof jail (Landlock ABI 8 + seccomp). There were no paid model calls and nothing touched
production.

Every attack is a test. Fixed problems have a regression test that **fails on `main`** (checked by
reverting the fix). Attacks that the code already withstood stay as regression nets.

| Test file | What it attacks |
|---|---|
| `tests/integration/test_break_webhooks.py` | signatures, replay, 8 concurrent copies of one delivery, oversized/chunked/lying bodies, non-object JSON, unknown events, bot commands |
| `tests/integration/test_break_idor.py` | every `/api/v1` route (read from the OpenAPI spec) called with another tenant's ids by repo-scoped VIEWER and REVIEWER keys, plus unauthenticated |
| `tests/unit/test_break_render.py` | 400-seed fuzz of hostile model text through the inline, teaching and summary layouts, plus a 100 KB answer |
| `tests/unit/test_break_jail.py` | 20 escape attempts against the real jail |
| `tests/unit/test_break_flags.py` | risky features off on a fresh install |
| `tests/integration/test_break_reliability.py` | model timeout, GitHub 500/502/403, Redis down, Postgres slow, failure-note leaks, the check run in degraded mode |
| `tests/integration/test_incremental_review.py::TestSameHeadRace` | two workers on one PR head |
| `tests/unit/test_llm.py::TestOversizedAnswersKeepTheirFindings` | a model reply that breaks the length contract |

## Fixed on this branch

| # | Severity | Problem (before) | Fix | Where |
|---|---|---|---|---|
| 1 | HIGH | When the model was down, or the budget was spent, or the PR was too big for the AI, the check run said `success` / "Ido: no issues". A required Ido check let an **unreviewed** PR through branch protection. | The check concludes `neutral` with the title "Ido: review incomplete". Findings still fail the check. `IDO_STATIC_ONLY` is unchanged. | `src/ido/review/check_run.py:78`, `pipeline.py`, `multi.py` |
| 2 | HIGH | Any field over the contract (description over 2,000 chars, 33 findings, 7 evidence lines) invalidated the whole reply. After one re-ask the review was **empty** and every finding was dropped, with no error. A PR could prompt-inject this on purpose. | `salvage()` trims to the contract. A length-only problem needs no second paid call. When items would be lost, the re-ask still runs and the trimmed reply is the floor, not an empty review. | `src/ido/llm/client.py:120` |
| 3 | HIGH | The webhook read **any** body size before checking the HMAC (the check needs the whole body). An unauthenticated caller could make the API buffer gigabytes. The billing webhook had the same problem with chunked bodies (it had no Content-Length to check). | `read_capped_body`: Content-Length checked first, chunked bodies capped while reading. `IDO_WEBHOOK_MAX_BODY_BYTES` defaults to 25 MB, which is GitHub's own cap. | `src/ido/api/security.py:75` |
| 4 | MEDIUM | A duplicate delivery with a new GUID, or `/ido review` during a running review, could be picked up by a second worker. That meant **two model calls** (double spend) and **two posted reviews** on one head. The unique index only fired after both posts had landed on GitHub. | Of two jobs running on the same head, the one that started first reviews. The other closes with a `job_deferred_to` marker and is re-queued if the winner dies. A stale running row (older than the job timeout) does not count. | `src/ido/review/incremental.py:470` |
| 5 | MEDIUM | The public "could not complete this review" note quoted the raw exception, so DB/network errors could put internal hosts, ports and DB users on a public PR. | The note gives the failure category and a job reference. The full error stays in the job row, the audit log and the dashboard. | `src/ido/review/jobs.py:417` |
| 6 | MEDIUM | A degraded review printed "⚠️ degraded…" and then "✅ Ido found nothing worth your time". | With no findings it now says the completed checks found nothing and that this is not an all-clear. | `src/ido/review/poster.py:75` |
| 7 | MEDIUM | With a slow or hung Postgres, webhooks, `/readyz` and jobs hung until the OS TCP timeout. There was no connect or statement timeout. | Postgres gets `connect_timeout=5` s and `statement_timeout=60` s (`IDO_DB_*`, `0` turns either off). sqlite and alembic are unchanged. | `src/ido/db/session.py:21` |
| 8 | LOW | The unauthenticated `/readyz` echoed DB/Redis error text (host, port, user). | It names only the exception class. The message goes to the log. | `src/ido/api/deps.py:38` |
| 9 | LOW | `/ido fix\|approve\|reject\|review` from a **bot** comment was acted on. Only resolution commands checked for bots. A CI bot that echoes attacker text could issue commands. The writer-permission check still applied. | All `/ido` commands ignore bot comments. | `src/ido/api/routers/webhooks.py:173` |
| 10 | LOW | Signed payloads with the wrong shape returned 500, which GitHub shows as an outage: a JSON list, string or number, a `pull_request` without `installation`, or an `issue_comment` without `repository`. | These now return 400 or "ignored". | `src/ido/api/routers/webhooks.py` |

## Attacked and held (no change needed)

- **Signatures:** missing, empty, `sha1=`, wrong case, non-hex, wrong secret and tampered body all get 401
  and store nothing. With no secret configured the webhook returns 503 (fail closed).
- **Replay:** the same GUID is deduped. Eight concurrent copies of one delivery produce one job and no
  5xx. With Redis down the delivery returns 500 and stores no row, so GitHub's redelivery works.
- **Tenant isolation / IDOR:** over 100 requests by scoped VIEWER and REVIEWER keys across every id-taking
  route leaked nothing. A mutation check (an unscoped key) makes the sweep fail, so the sweep is real.
  Unauthenticated requests get 401 or 429 everywhere. A 500 on `/api/v1` is generic and carries a request
  id.
- **Render guard:** 1,200 fuzzed bodies plus 4,500 in an exploratory run had 0 live mentions, links,
  HTML, references or footnotes. A rejected body falls back to fenced text, so the finding is never
  dropped. Bodies stay under 65,536 characters.
- **Proof jail:** the jail blocked `/proc/1/environ`, the worker's environ and mem, `/etc/passwd`,
  `/home`, symlink and hardlink tricks, writes outside the scratch dir, `/dev/shm`, the read-only repo,
  TCP, UDP and the docker socket. Orphans are killed with the process group. A SIGTERM-proof sleep is
  killed at the budget. A fork bomb stops at 16. Output is capped at 64 KB and the scratch dir at 64 MB.
  Env secrets are not inherited. `socketpair()` works, but it is local only and harmless.
- **Auto-merge:** prodfix, proof, the money guard, check runs, self-serve, live billing and the Martian
  bench are all **off** on a fresh install. With prodfix off, the intake returns 404. A merge is pinned
  to the proven head SHA (`merge_pull(sha=…)`), behind every hard gate in `src/ido/prodfix/policy.py` (kill switch, opt-in, trusted origin, proven regression, CI green from expected apps, …).
- **GitHub 500/502/403 rate limit:** the job is marked `failed` with the error and raised so RQ retries
  it, nothing is posted, and one note goes out after the last attempt.
- **Model timeout:** the review finishes in degraded mode and says so (now without the false all-clear
  or the green check).

## Not fixed (too big or a design decision)

| Severity | Issue | Where | Repro / note |
|---|---|---|---|
| MEDIUM | The rate limiter is per process (in memory). With N API replicas the limits multiply. The client IP is the socket peer, so behind a reverse proxy every caller shares one auth-failure bucket. | `src/ido/api/v1/ratelimit.py:16`, `src/ido/api/v1/auth.py:158` | Run 2 API replicas: each allows 120/min per key. Fix: a Redis window behind the same interface, plus a trusted proxy header (prodfix already has `IDO_PRODFIX_TRUSTED_IP_HEADER`). The demo runs one API container. |
| MEDIUM | A forced `/ido review` by a writer and a webhook job on the same head can still run at the same time. A forced job defers only to forced jobs, by design. The second post is caught by the unique index only after it lands on GitHub, so the comment can be duplicated. | `src/ido/review/pipeline.py:752` | The window is narrow (needs a writer command within seconds of a push). The proper fix is a pre-post claim (`status='posting'` in the unique partial index), which needs a migration plus crash-recovery rules. |
| LOW | `GET /api/v1/jobs/{id}` shows the first line of `job.error` to the tenant's own VIEWERs. It is authenticated and same-tenant, but it can still contain internal host names. | `src/ido/api/v1/views.py:254` | Map it with `public_failure_reason()` for non-admin roles. |
| LOW | When the render guard rejects the summary, the fallback summary drops the "Review details" caveats. The finding rows are kept. | `src/ido/review/poster.py` `_safe_summary` | This only happens on a guard rejection, which is a hostile-text path. |
| LOW | The prodfix intake builds the body with `raw += chunk` (quadratic). It is capped at 256 KB, so this is cosmetic. | `src/ido/api/routers/prodfix.py:123` | Could use `read_capped_body`. |
| INFO | The full Postgres behaviour of the same-head race (row timing across two real workers) and of the new statement timeout was tested on sqlite and with psycopg's conninfo, **not** against a live Postgres. No local test Postgres was available, and the production one was off limits. | `tests/integration/test_incremental_review.py` | Run with `IDO_TEST_POSTGRES_URL` set on a throwaway database. |

## How to re-run

```
uv run pytest -q tests/integration/test_break_*.py tests/unit/test_break_*.py \
  tests/integration/test_incremental_review.py::TestSameHeadRace \
  tests/unit/test_llm.py::TestOversizedAnswersKeepTheirFindings
```
