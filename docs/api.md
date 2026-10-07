# API Surface — current state

Phase 0 ships the health endpoints only. The table below is the full planned
surface from the development plan; statuses mark what exists today.

| Method | Path | Auth | Purpose | Status |
|---|---|---|---|---|
| GET | `/healthz` | none | Process liveness (no I/O) | ✅ Phase 0 |
| GET | `/readyz` | none | Postgres + Redis readiness, 503 on failure | ✅ Phase 0 |
| POST | `/api/webhooks/github` | HMAC | Ingest PR webhooks | 🔜 Phase 1 |
| POST | `/api/admin/reviews` | bearer | Manual review trigger | 🔜 Phase 1 |
| GET | `/api/admin/jobs/{job_id}` | bearer | Job status/timings | 🔜 Phase 1 |
| GET | `/api/admin/reviews/{review_id}` | bearer | Findings + gate results | 🔜 Phase 1 |
| GET | `/api/admin/audit` | bearer | Audit query | 🔜 Phase 2 |
| GET | `/api/admin/findings/{id}` | bearer | Finding + gate checks | 🔜 Phase 2 |
| GET | `/api/admin/fixes/{id}` | bearer | Fix-request status | 🔜 Phase 5 |
| POST | `/api/admin/fixes/{id}/regenerate-preview` | bearer | Debug: rebuild preview | 🔜 Phase 5 |
| GET | `/metrics` | none | Prometheus | 🔜 Phase 6+ |

Conventions established in Phase 0:

- Every response carries an `X-Request-ID` header (accepted from callers, generated otherwise).
- Errors are JSON: `{"error": {"code": "...", "request_id": "..."}}`.
- Admin endpoints take a bearer token (`IDO_ADMIN_TOKEN`) and are never public.
