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
| 1 | HIGH | When the model was down, or the budget was spent, or the PR was too big for the AI, the check run said `success` / "Ido: no issues". A required Ido check let an **unreviewed** PR through branch protection. | The check concludes **`failure`** with the title "Ido: review incomplete" (`IDO_CHECK_INCOMPLETE_CONCLUSION=failure\|neutral\|action_required`). The first version of this fix used `neutral`, which branch protection also counts as a pass (corrected after review, row R1). A finding at `IDO_CHECK_RUN_FAIL_ON` still fails the check. `IDO_STATIC_ONLY` is unchanged. | `src/ido/review/check_run.py:84`, `pipeline.py`, `multi.py` |
| 2 | HIGH | Any field over the contract (description over 2,000 chars, 33 findings, 7 evidence lines) invalidated the whole reply. After one re-ask the review was **empty** and every finding was dropped, with no error. A PR could prompt-inject this on purpose. | `salvage()` trims prose to the contract; **code fields (patch, suggested fix, evidence) are never cut** (row R4). A length-only problem needs no second paid call. When items would be lost, the re-ask still runs and the trimmed reply is the floor, not an empty review. Dropped items are counted (`usage.dropped_items`) and make the review **incomplete** (row R2). | `src/ido/llm/client.py:128` |
| 3 | HIGH | The webhook read **any** body size before checking the HMAC (the check needs the whole body). An unauthenticated caller could make the API buffer gigabytes. The billing webhook had the same problem with chunked bodies (it had no Content-Length to check). | `read_capped_body`: Content-Length checked first, chunked bodies capped while reading. `IDO_WEBHOOK_MAX_BODY_BYTES` defaults to 25 MB, which is GitHub's own cap. | `src/ido/api/security.py:75` |
| 4 | MEDIUM | A duplicate delivery with a new GUID, or `/ido review` during a running review, could be picked up by a second worker. That meant **two model calls** (double spend) and **two posted reviews** on one head. The unique index only fired after both posts had landed on GitHub. | Of two jobs running on the same head, the one that started first reviews, decided under a per-PR lock (row R3). The other closes with a `job_deferred_to` marker and is re-queued if the winner dies. A stale running row (older than the job timeout) does not count. Before posting, a review claims its head (row R10). | `src/ido/review/incremental.py:415` |
| 5 | MEDIUM | The public "could not complete this review" note quoted the raw exception, so DB/network errors could put internal hosts, ports and DB users on a public PR. | The note gives the failure category and a job reference. The full error stays in the job row, the audit log and the dashboard. | `src/ido/review/jobs.py:417` |
| 6 | MEDIUM | A degraded review printed "⚠️ degraded…" and then "✅ Ido found nothing worth your time". | With no findings it now says the completed checks found nothing and that this is not an all-clear. | `src/ido/review/poster.py:75` |
| 7 | MEDIUM | With a slow or hung Postgres, webhooks, `/readyz` and jobs hung until the OS TCP timeout. There was no connect or statement timeout. | Postgres gets `connect_timeout=5` s and `statement_timeout=60` s (`IDO_DB_*`, `0` turns either off), merged with any `options=` already in `IDO_DATABASE_URL` (row R7). Row-lock waits now cancel at 60 s too. PgBouncer/Supavisor refuse the `options` startup parameter: set `IDO_DB_STATEMENT_TIMEOUT_MS=0` there (docs/configuration.md). sqlite and alembic are unchanged. | `src/ido/db/session.py:21` |
| 8 | LOW | The unauthenticated `/readyz` echoed DB/Redis error text (host, port, user). | It names only the exception class. The message goes to the log. | `src/ido/api/deps.py:38` |
| 9 | LOW | `/ido fix\|approve\|reject\|review` from a **bot** comment was acted on. Only resolution commands checked for bots. A CI bot that echoes attacker text could issue commands. The writer-permission check still applied. | All `/ido` commands ignore bot comments. | `src/ido/api/routers/webhooks.py:173` |
| 10 | LOW | Signed payloads with the wrong shape returned 500, which GitHub shows as an outage: a JSON list, string or number, a `pull_request` without `installation`, or an `issue_comment` without `repository`. | The shape is checked by an explicit model **before** ingest: a wrong shape is 400, a real error inside ingest stays 500 and is logged (row R5). A PR by a deleted account (`"user": null`) is reviewed as `ghost`. | `src/ido/github/webhook_payloads.py`, `src/ido/api/routers/webhooks.py` |

## Fixed after the independent review of this branch (PR #47)

An independent review of the fixes above found real problems. Each fix has a test that fails without it
(checked by putting the old code back).

| # | Severity | Problem in the first fix | Fix | Test |
|---|---|---|---|---|
| R1 | HIGH | An incomplete review concluded `neutral`. GitHub branch protection treats `neutral` as a pass, so the "fix" for row 1 still let an unreviewed PR merge. | `failure` by default, title "Ido: review incomplete" (with findings: "Ido: review incomplete, N issues"). `IDO_CHECK_INCOMPLETE_CONCLUSION=failure\|neutral\|action_required`. | `tests/unit/test_check_run.py::TestIncompleteReviewNeverPasses`, `test_break_reliability.py` |
| R2 | HIGH | `usage.degraded` was never read, and an answer whose **every** item was invalid salvaged to an empty, valid object (`repaired=True, degraded=False`): "found nothing" and a green check. A PR can prompt for that. | `LLMUsage.dropped_items`. A degraded answer or any dropped item sets a "Partial AI review … not a complete review" note in both pipelines, so the check is incomplete (R1). | `test_break_review_fixes.py::TestEveryItemInvalid` (single + multi, through the real LiteLLM client) |
| R3 | HIGH | Two same-head jobs could each defer to the other (RQ says "started" while the row still says "queued"), and the head was never reviewed. | Marking a job running and the defer decision are one step under `pg_advisory_xact_lock` per PR (process lock on sqlite, single-process only). First to start wins; same-head jobs are never debounce candidates. | `test_incremental_review.py::TestSameHeadRace` (explicit thread interleaving; queued-in-Redis case) |
| R4 | MEDIUM | `salvage()` cut code: a cut patch could reach `git apply`, a cut fix a suggestion block. | Code fields are marked (`CODE_FIELD`). Over the limit, a fix or patch is dropped (an empty patch is the "no safe fix" answer); evidence keeps whole quotes only. | `tests/unit/test_llm.py::TestCodeIsNeverCut` |
| R5 | MEDIUM | `KeyError/TypeError/AttributeError` around the whole ingest turned real bugs into 400 and rejected a PR by a deleted account (`user: null`). | Explicit payload model before ingest (400 for a wrong shape, nothing recorded); errors inside ingest are 500 with `logger.exception`; ghost authors are reviewed. | `test_break_review_fixes.py::TestWebhookShape` |
| R6 | MEDIUM | RQ 2.12 calls `on_failure` on every failed attempt, so the first failure marked the job dead and posted the failure note while retries were still to come. | Return early while `rq_job.retries_left > 0`. | `test_break_review_fixes.py::TestDeathOnlyOnTheLastAttempt` |
| R7 | LOW | `connect_args["options"]` replaced any `options=` in `IDO_DATABASE_URL` (e.g. a `search_path`). | Merged; the URL's own `-c` settings come last and win; a URL `connect_timeout` wins too. Pooler and lock-wait notes in docs. | `test_break_review_fixes.py::TestDatabaseUrlOptions` |
| R8 | LOW | The `/api/v1` body cap read only Content-Length, so a chunked body of any size reached the JSON parser. | Pure ASGI middleware that wraps `receive`, stops at the cap (413) and replays the body. | `test_break_review_fixes.py::TestApiBodyCap` |
| R9 | MEDIUM | (open item) The rate limiter was per process, and per-IP buckets used the socket peer (one shared bucket behind a proxy). | `IDO_API_RATE_LIMIT_BACKEND=redis`: one sorted-set window for all replicas, in-memory fallback (logged) while Redis is down. `IDO_API_TRUSTED_IP_HEADER`: client IP from the proxy header, never trusted unless configured. Both off by default. | `tests/unit/test_ratelimit_shared.py` |
| R10 | MEDIUM | (open item) A forced `/ido review` and a webhook job on one head could both post. | Pre-post claim: status `posting` is committed before the GitHub call, under a new unique index on `posted` + `posting` (alembic `review_0001`, additive). A failed post releases its claim; a claim of an earlier attempt of the same job, or older than `IDO_JOB_TIMEOUT_SECONDS`, is reclaimed (audited `post_claim_reclaimed`). | `test_break_review_fixes.py::TestPostClaim`, `test_claim_migration_down_and_up` |
| R11 | LOW | (open item) `GET /api/v1/jobs/{id}` (and job lists) showed the raw first error line to VIEWERs. | Non-admin roles get `public_failure_reason()`; REPO_ADMIN keeps the first line. | `test_api_v1.py::TestJobErrorByRole` |

## Fixed in the second review round (re-check of d5aaf1d)

| # | Severity | Problem | Fix | Test |
|---|---|---|---|---|
| F0 | TEST | `test_claim_migration_down_and_up` failed on real Postgres 16: it ran the migration inside a connection that had already begun a transaction, so alembic's `autocommit_block` (needed for `CREATE INDEX CONCURRENTLY`) asserted. The CLI was fine. | The test now runs the migration like `alembic/env.py`: a fresh connection, the migration context owns the transaction. | `test_break_review_fixes.py::test_claim_migration_down_and_up` (sqlite and Postgres 16) |
| F1 | MEDIUM | On an UNCLEAR post outcome (read timeout, 5xx after the write, job timeout mid-request, stale reclaim after a killed worker) the claim was released or reclaimed and the retry posted a second review. The HTTP backoff also resent the review POST on a 5xx by itself. | Only an error that proves nothing was created (a 4xx, a connection that never opened) frees the claim. Otherwise it stays (`post_outcome_unknown` audit). Every reclaim lists the PR's reviews first and adopts the one on the claimed head whose body is the claimed summary (`post_claim_adopted`); a failed list stops the reclaim. The review POST is never resent on a 5xx (403/429 still wait) and carries `commit_id`. The failure note no longer says "No findings were posted" while a claim is unclear. | `test_break_fix2_unclear_post.py` (each path, single + multi) |
| F2 | LOW | `queued_in_redis` (2 s connect + 2 s read, up to 5 jobs) ran under the per-PR start lock and the transaction. | All Redis reads of one `superseded_by` share a 0.5 s budget (connect + read); over it = "not queued" (the job reviews). | `test_break_fix2_misc.py::test_superseded_by_spends_at_most_the_redis_budget`, `...silent_server` |
| F3 | LOW | `client_ip` took the LEFTMOST `X-Forwarded-For` entry, which the client controls. | The RIGHTMOST entry (the one the trusted proxy appended), validated as an IP, else the socket peer. Same rule for `IDO_PRODFIX_TRUSTED_IP_HEADER`. nginx and Caddy examples in docs/configuration.md. | `test_break_fix2_misc.py::TestTrustedHeaderIp` |
| F4 | LOW | With Redis down, every request paid the 0.5 s Redis timeout before the in-memory fallback. | Circuit breaker: after a failure Redis is skipped for 30 s. | `test_break_fix2_misc.py::test_breaker_*` |
| F5 | LOW | `on_review_job_death` returned early whenever retries remained, but RQ never retries a STOPPED job, so a stopped job was never marked dead. | Early return only when retries remain AND the RQ status is not STOPPED. RQ 2.12 runs `on_stopped` (not `on_failure`) for a stopped work horse, so review jobs are also enqueued with `on_stopped=on_review_job_stopped` (dead + note). | `test_break_fix2_misc.py::test_stopped_*`, `test_on_stopped_*` |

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
| LOW | When the render guard rejects the summary, the fallback summary drops the "Review details" caveats. The finding rows are kept. | `src/ido/review/poster.py` `_safe_summary` | This only happens on a guard rejection, which is a hostile-text path. |
| LOW | The prodfix intake builds the body with `raw += chunk` (quadratic). It is capped at 256 KB, so this is cosmetic. | `src/ido/api/routers/prodfix.py:123` | Could use `read_capped_body`. |
| INFO | The Postgres paths were run against a throwaway Postgres 16 (`IDO_TEST_POSTGRES_URL`, see "How to re-run"); the `pg_advisory_xact_lock` race between two real worker PROCESSES is still covered by thread interleaving only. | `tests/integration/test_incremental_review.py` | Results below. |
| LOW | The Redis rate-limit window uses wall-clock time, so replicas need roughly synced clocks (NTP). Under heavy contention a request can be refused slightly early (never admitted over the limit). | `src/ido/api/v1/ratelimit.py` | By design; documented. |
| LOW | A worker killed mid-post (or a post with an unclear outcome whose job then runs out of retries) holds the head until its claim is stale (`IDO_JOB_TIMEOUT_SECONDS`); the next job verifies on GitHub before posting. An adopted review gets no inline-comment ids, check run or proofs from the retry. | `src/ido/review/post_claim.py` | Trade-off: never a duplicate review; a late review in that rare case. |

## How to re-run

```
uv run pytest -q tests/integration/test_break_*.py tests/unit/test_break_*.py \
  tests/integration/test_incremental_review.py::TestSameHeadRace \
  tests/unit/test_llm.py::TestOversizedAnswersKeepTheirFindings \
  tests/unit/test_llm.py::TestCodeIsNeverCut tests/unit/test_check_run.py \
  tests/unit/test_ratelimit_shared.py tests/integration/test_api_v1.py::TestJobErrorByRole

# the DB tests on a throwaway Postgres 16 (never a real database: it is dropped per test)
docker run -d --rm --name ido-pg -e POSTGRES_PASSWORD=ido -e POSTGRES_DB=ido_test \
  -p 127.0.0.1:55433:5432 postgres:16-alpine
IDO_TEST_POSTGRES_URL=postgresql+psycopg://postgres:ido@127.0.0.1:55433/ido_test \
  uv run pytest -q tests/integration/test_break_*.py \
  tests/integration/test_incremental_review.py tests/unit/test_check_run.py \
  tests/integration/test_api_v1.py
```
