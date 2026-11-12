# API Surface — current state

Phase 1 ships the ingestion + admin surface of the vertical slice. The table
below is the full planned surface from the development plan; statuses mark
what exists today.

| Method | Path | Auth | Purpose | Status |
|---|---|---|---|---|
| GET | `/healthz` | none | Process liveness (no I/O) | ✅ Phase 0 |
| GET | `/readyz` | none | Postgres + Redis readiness, 503 on failure | ✅ Phase 0 |
| POST | `/api/webhooks/github` | HMAC | Ingest PR webhooks (`pull_request` opened/synchronize/reopened/ready_for_review + `ping`) | ✅ Phase 1 |
| POST | `/api/admin/reviews` | bearer | Manual review trigger `{repo, pr_number, commit_sha?}` | ✅ Phase 1 |
| GET | `/api/admin/jobs/{job_id}` | bearer | Job status, attempts, timings, usage/cost | ✅ Phase 1 |
| GET | `/api/admin/reviews/{review_id}` | bearer | Review + findings + gate results | ✅ Phase 1 |
| GET | `/api/admin/audit` | bearer | Audit query (`action`, `entity_type`, `entity_id`, `actor`, `job_id`, `limit`) | ✅ Phase 2 |
| GET | `/api/admin/findings/{id}` | bearer | Finding + gate checks | 🔜 Phase 2 (later half) |
| GET | `/api/admin/fixes/{id}` | bearer | Fix-request status | 🔜 Phase 5 |
| POST | `/api/admin/fixes/{id}/regenerate-preview` | bearer | Debug: rebuild preview | 🔜 Phase 5 |
| GET | `/metrics` | none | Prometheus | 🔜 Phase 6+ |

Conventions established in Phase 0:

- Every response carries an `X-Request-ID` header (accepted from callers, generated otherwise).
- Errors are JSON: `{"error": {"code": "...", "request_id": "..."}}`.
- Admin endpoints take a bearer token (`IDO_ADMIN_TOKEN`) and are never public.

## Webhook endpoint detail

`POST /api/webhooks/github` — order of operations is load-bearing:

1. `X-Hub-Signature-256` verified against the **raw body** (HMAC-SHA256,
   constant-time compare). No secret configured → 503 (fail closed).
2. Delivery GUID (`X-GitHub-Delivery`) deduped via the `deliveries` table.
3. `pull_request` payloads with processed actions upsert installation →
   repository → PR rows, create a `review_jobs` row, enqueue the RQ job
   (inside the same transaction — enqueue failure rolls everything back so
   GitHub's redelivery reprocesses cleanly).
4. Draft PRs are ignored until `ready_for_review`.

Responses: `202 {"status":"enqueued","job_id":...}` · `200 {"status":"pong"}` ·
`200 {"status":"duplicate"}` · `200 {"status":"ignored"}` · `401` bad
signature · `503` not configured.

## Admin endpoints detail

- `POST /api/admin/reviews` `{"repo": "owner/name", "pr_number": 7}` — the
  demo workhorse. Repo must already be known from a webhook (404 otherwise).
  Enqueues a `manual`-trigger job.
- `GET /api/admin/jobs/{job_id}` — status (`queued|running|succeeded|failed|dead`),
  attempts, worker id, timing timestamps, token usage.
- `GET /api/admin/reviews/{review_id}` — summary, models/prompt version,
  GitHub comment id, and every finding with gate status + rejection reason.

## Benchmark endpoint

- `GET /api/eval/bench/latest` (public, read-only, no auth): the newest **measured**
  benchmark summary per configuration (`static`, `single`, `multi`, `multi-mcp`,
  `pragent`), read from `eval/results/bench/latest.json` (`IDO_BENCH_RESULTS_DIR`).
  Each entry has `overall` (precision, recall, f1, fpr_clean_prs, false_discovery,
  line_grounding, evidence_grounding, latency p50/p95, cost and tokens per review,
  `targets` with met/not met), `splits` (tuning / heldout), `by_area`, `by_agent`.
  `404 {"error":{"code":"no_results"}}` before any run. Fake-provider runs never
  appear here. Produced by `ido eval run` (see `docs/report/bench.md`).
