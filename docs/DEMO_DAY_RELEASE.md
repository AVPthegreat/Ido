# Demo day release (12 Dec 2026)

One branch, `ido/demo-day-final`, holds #45-#49. They were merged onto `main` (18c9b05) in that
order and tested together. Anything new is OFF unless this page says otherwise.

## What it contains

| PR | Contents |
|---|---|
| #45 | Proofs can run under gVisor: `IDO_PROOF_SANDBOX=docker` + `IDO_PROOF_DOCKER_RUNTIME=runsc`. If runsc is missing, proofs are skipped (fail closed). Ido never falls back to runc on its own. |
| #46 | Trust page: `GET /api/v1/stats/trust` and the dashboard `#/trust` (proof outcomes, silence, cost and speed, money/data level). Read-only, scoped like `/stats/spend`. |
| #47 | Break and rebuild: red-team fixes R1-R11 and F0-F5 (docs/BREAK_REPORT.md). Includes the incomplete-review check, the pre-post claim, webhook body cap, DB timeouts, the public `/readyz` and the shared rate limiter. |
| #48 | Demo kit: `examples/demo-day/` (4 PRs), `ido demo-day [--check]`, docs/DEMO_DAY_RUNBOOK.md. After proofs, the check run's title and summary are edited ("Ido: N issues, M proven"). The edit never changes the conclusion. |
| #49 | Teaching mode showcase: `topRepeats` and `timeline` in `/api/v1/teaching/overview`, the "Class insights" page, the hint-is-not-the-fix rule, and `ido teaching-demo` / `examples/teaching-demo/run.sh`. |

Integration-only changes:

- `alembic/versions/demoday_0001`: merges `review_0001` and `trust_0001` back into one head. No
  schema change.
- `src/ido/api/deps.py`: one `/readyz` failure helper. #45 and #47 each added the same one.
- `check_run.py`: the proof edit on an incomplete review keeps the incomplete wording
  ("Ido: review incomplete, N issues, M proven"). The conclusion stays `failure`.

## New settings

| Env | Default | Changes behaviour on deploy? |
|---|---|---|
| `IDO_CHECK_INCOMPLETE_CONCLUSION` | `failure` (`neutral`, `action_required`) | **Yes**, if `IDO_CHECK_RUN_ENABLED=true`: a review that did not fully run (model down, budget spent, PR too big, items dropped) concludes `failure` instead of `success` or `neutral` (findings below `IDO_CHECK_RUN_FAIL_ON` used to conclude `neutral`). A required Ido check now blocks such PRs. |
| `IDO_DB_CONNECT_TIMEOUT_SECONDS` | `5` (0 = off) | **Yes** (Postgres): a connection attempt fails after 5 s. |
| `IDO_DB_STATEMENT_TIMEOUT_MS` | `60000` (0 = off) | **Yes** (Postgres): any statement over 60 s is cancelled. Alembic is not limited. |
| `IDO_WEBHOOK_MAX_BODY_BYTES` | `26214400` (25 MB, GitHub's own cap) | **Yes**, in practice only for non-GitHub traffic: larger webhook bodies get 413. |
| `IDO_PROOF_DOCKER_RUNTIME` | `""` (Docker's default runc; `runc`, `runsc`) | No. Any other value fails at settings load. |
| `IDO_API_RATE_LIMIT_BACKEND` | `memory` (`redis`) | No |
| `IDO_API_TRUSTED_IP_HEADER` | empty (socket peer) | No |

Other behaviour that changes on deploy, with no flag:

- **Public `/readyz`:** the body is now only the status, plus the exception type for a failed
  check: `{"status":"degraded","checks":{"postgres":"down: OperationalError","redis":"ok"}}`. It no
  longer carries proof or setup details or error messages. Use `ido check-config` and the API log
  for those.
- **Degraded reviews:** a degraded review no longer posts "found nothing worth your time". Its
  public failure note shows a category and a job reference, not the raw exception.
- **Jobs API errors:** only REPO_ADMIN keys see a job's raw error line.
- **Bot `/ido` fix commands** are ignored. A signed webhook with the wrong shape gets 400, not 500.
- **Duplicate reviews:** the first job on a PR head runs; later ones defer. A review claims its
  head (status `posting`) before posting, so a head gets at most one posted review.
- **`IDO_PRODFIX_TRUSTED_IP_HEADER` with `X-Forwarded-For`:** Ido now uses the rightmost entry,
  not the leftmost.
- **Check run after proofs:** when the check run is on, one PATCH edits its output only: title and
  summary.

Teaching mode stays opt-in (`mode: teaching` per repo).

## Migrations

`proof_0003` → `trust_0001` (index `ix_reviews_status_created`, CONCURRENTLY) and `review_0001`
(nullable `reviews.claimed_at` and the unique index `ix_reviews_post_claim_unique`, which replaces
`ix_reviews_posted_unique`, CONCURRENTLY) → `demoday_0001` (merge, single head). All additive. On
Postgres 16 the sequence upgrade heads, then downgrade to `proof_0003`, then upgrade again was
tested.

## Deploy (live Ido)

Commands are from docs/DEPLOY.md §6-7. `DC` means
`docker compose --env-file /etc/ido/ido.env -f docker-compose.yml -f deploy/docker-compose.prod.yml`.

1. **Backup:**
   `DC exec -T postgres pg_dump -U ido -Fc ido > /var/backups/ido-pre-demoday-$(date +%F).dump`.
   Note the current commit and `IDO_IMAGE_TAG` for rollback.
2. **Decide on the check conclusion:** if the Ido check is required in branch protection, keep
   `IDO_CHECK_INCOMPLETE_CONCLUSION=failure`. Set `neutral` only if blocking on a degraded review is
   unwanted.
3. **Build:**
   `cd /opt/ido && git fetch && git checkout <merge commit>`, then
   `export IDO_IMAGE_TAG=$(git rev-parse --short HEAD)`.
4. **Up:** `DC up -d --build`. The `migrate` service runs `alembic upgrade heads` before api and
   worker start. Check that `DC run --rm migrate alembic current` shows `demoday_0001`.
5. **Smoke checks:**
   - `curl -s https://<host>/healthz` returns `{"status":"ok"}`.
   - `curl -s https://<host>/readyz` returns `{"status":"ok","checks":{"postgres":"ok","redis":"ok"}}`
     and nothing else.
   - `curl -s -o /dev/null -w '%{http_code}' https://<host>/` returns `200` (dashboard).
   - `curl -s -o /dev/null -w '%{http_code}' https://<host>/api/v1/me` with no key returns `401`.
   - `DC exec api ido check-config` shows no new WARNING, and the proof runtime is as expected.
   - Open a test PR on the demo repo: the review is posted and, if enabled, the check run appears.

## Rollback

1. `DC run --rm migrate alembic downgrade proof_0003`. Run it while the new code is still checked
   out, because the old code does not have the new revision files. This drops the trust index and
   `claimed_at`, turns any in-flight `posting` row into `failed`, and restores
   `ix_reviews_posted_unique`.
2. `git checkout <previous commit>`, `export IDO_IMAGE_TAG=<previous tag>`, `DC up -d` (the old
   images are still on disk).
3. Same smoke checks. Note that the old `/readyz` shows more detail.
4. If the downgrade fails, restore the backup:
   `DC exec -T postgres pg_restore -U ido -d ido --clean < /var/backups/ido-pre-demoday-<date>.dump`.

## Test record (integration branch, 9 Dec 2026)

| Check | Result |
|---|---|
| `uv run pytest` (sqlite; run as `tests/unit` + `tests/integration`) | 4150 passed, 1 skipped + 1525 passed, 24 skipped: **5675 passed, 25 skipped, 0 failed** |
| Postgres 16 (`IDO_TEST_POSTGRES_URL`): `test_break_*`, `test_incremental_review`, `test_api_v1*`, `test_api_trust`, `test_teaching*`, `test_proof_*` (integration + unit), `test_check_run*` | **1013 passed, 3 skipped, 0 failed** |
| Alembic on Postgres 16: upgrade heads -> downgrade proof_0003 -> upgrade heads | OK, single head `demoday_0001` |
| `ruff check`, `ruff format --check`, `mypy src` | clean (204 source files) |
| IDO-FE `npx tsc -b` / `npx vitest run` / `npm run build` | OK / 110 passed (13 files) / OK (existing >500 kB chunk warning) |
| `uv run ido demo-day --check`, `examples/teaching-demo/run.sh` | exit 0, exit 0 |
