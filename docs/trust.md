# The Trust page: what each number means and its exact query

Dashboard: `#/trust`. API: `GET /api/v1/stats/trust?days=N` (1-365, default 30).
Code: `src/ido/api/v1/trust.py`. Tests: `tests/integration/test_api_trust.py`,
`tests/unit/test_trust_benchmarks.py`, `IDO-FE/src/test/trust.test.tsx`.

Rules for every number on the page:

- It comes from rows Ido already stores. Nothing is estimated or filled in.
- When the rows a number needs do not exist, the API returns `null` and the page shows
  "not measured" (or "no reviews" when nothing was reviewed at all). Never 0.
- Each tile links here ("How it is counted"); the anchors below are those links.

**Window.** UTC days, today included: `window_start = today 00:00 UTC - (N-1) days`
(the same as `/stats/overview` and `/stats/spend`).

**Tenant isolation.** Read scope required. The repositories are those of
`spend._visible_repos(principal)`: every repository for an unrestricted key; only the
key's repositories otherwise; a `student` gets nothing for the repositories where they
see only their own pull requests (class-wide numbers would reveal classmates' work).
Every query below carries `pull_requests.repository_id IN (:visible)`.

"Posted reviews in the window" below means:

```sql
reviews r JOIN pull_requests p ON p.id = r.pull_request_id
WHERE p.repository_id IN (:visible)
  AND r.status = 'posted'
  AND r.created_at >= :window_start
```

## 1. Findings and proof

### Findings posted

Findings Ido posted as inline comments, on posted reviews in the window (the same set
as the Acceptance page):

```sql
SELECT f.severity, f.proof_status, f.proof->>'reason', fs.status, count(*)
FROM findings f JOIN <posted reviews in the window> ON r.id = f.review_id
LEFT JOIN finding_states fs ON fs.finding_id = f.id
WHERE f.comment_id IS NOT NULL
GROUP BY 1, 2, 3, 4
```

`findings.posted` is the sum; `bySeverity` splits it. "Serious" = `critical` or `high`
(the severities the proof stage tries, `ido.proof.stage.SERIOUS`). A finding stored but
never posted (gate-rejected, over the inline cap) is not counted.

### Proof outcomes

For the serious posted findings, from `findings.proof_status` (written by
`ido.proof.stage._record`):

| Bucket | Rule |
|---|---|
| proven | `proof_status = 'proven'`: the test fails on the PR head and passes on the base |
| not proven | `proof_status = 'not_proven'` |
| error | `proof_status = 'error'` (model call, snapshot or sandbox failed) |
| skipped: sandbox unavailable | `skipped` and `proof.reason` starts with `sandbox unavailable` |
| skipped: budget cap | `skipped` and the reason mentions a cap (per-review attempt cap, per-review cost cap, `cost cap: ...`) |
| skipped: no runner | `skipped` and the reason starts with `no proof runner` (language not supported) |
| skipped: other | any other skip reason |
| stopped by the time budget | `proof_status IS NULL` and the key is in the review's `models.proof.budget_stopped_keys` |
| not attempted | `proof_status IS NULL` otherwise (proof off for the repository, or posted before proof existed) |

The time-budget query, in chunks of keys:

```sql
SELECT count(*) FROM findings f JOIN <posted reviews in the window> ...
WHERE f.comment_id IS NOT NULL AND f.proof_status IS NULL
  AND f.severity IN ('critical','high') AND f.external_key IN (:stopped_keys)
```

### Proof precision

Human verdicts only (the resolution workflow; `finding_states.status`):

```
precision = proven AND RESOLVED
          / proven AND (RESOLVED or DISMISSED or FALSE_POSITIVE)
```

Strict on purpose: a proven finding a human DISMISSED counts against it, even though
"won't fix" does not mean "wrong". Observed outcomes (`fixed`, `ignored`) are not
human verdicts and are left out. `null` while no proven finding has a human verdict;
the page then says "no human verdict yet" (or "no proven findings").

## 2. Silence on clean pull requests

### Silence

```
reviewed = distinct p.id over posted reviews in the window
commented = distinct p.id over posted reviews in the window that have
            a finding with comment_id IS NOT NULL
silent_share = (reviewed - commented) / reviewed      (null when reviewed = 0)
```

A pull request is silent when none of its posted reviews in the window carried an
inline comment. "Reviews posted" is the count of posted reviews in the window.

### Nothing found

Posted reviews in the window with zero inline comments. Such a review's summary is the
one-line "Nothing found" verdict plus the receipt (`N findings · cost $x · model y · Ts`,
`ido.review.poster.Receipt`). Reviews posted before the receipt shipped are
counted too; their summary has no receipt line.

## 3. Cost and speed

### Cost

Model spend from `llm_spend`, attributed to review jobs exactly like `/stats/spend`
(`spend._attributed("review")`): one AI review = one job's calls in the window.

```sql
SELECT s.review_job_id, sum(s.cost_usd)
FROM llm_spend s JOIN review_jobs j ON j.id = s.review_job_id
JOIN pull_requests p ON p.id = j.pull_request_id
WHERE s.created_at >= :window_start AND p.repository_id IN (:visible)
GROUP BY s.review_job_id
```

Total = sum; median = median of the per-job sums (`null` with no rows: "not measured"
when reviews were posted but no spend was recorded, e.g. static-only reviews or spend
tracking not yet on). One-click fix spend is not a review and is not counted here; the
Usage page shows it.

### Time to first comment

Per pull request: its **first ever** `review_posted` audit event, counted when that event
is in the window; the time is from the enqueue of the job that posted it (the webhook
reaching Ido) to the event.

```sql
SELECT j.pull_request_id, a.occurred_at, j.enqueued_at
FROM audit_events a JOIN review_jobs j ON j.id = a.job_id
JOIN pull_requests p ON p.id = j.pull_request_id
WHERE a.action = 'review_posted' AND p.repository_id IN (:visible)
-- in Python: earliest occurred_at per pull request; keep it if >= :window_start;
-- minutes = occurred_at - enqueued_at; p50 / p90 by linear interpolation
```

Not measured (not stored, so not shown): time from the pull request being opened (the
PR may predate the installation), and time to the proof edit on a comment.

## 4. Money and data-loss guard

### Money guard

Per pull request with a posted review in the window: the level stored on its latest
posted review in the window that has one (`reviews.models.money_risk.level`, written by
`ido.static_analysis.stage` when `IDO_MONEYGUARD_ENABLED=true`). Levels: `high`,
`incomplete`, `low`, `none` (definitions in `docs/moneyguard.md`). "Checked" = pull
requests with a level; reviewed pull requests without one ran without the guard.

Known gap: this is the rule-graded level. On the multi pipeline the posted summary line
can be raised by the money specialist's verified findings
(`MoneyRisk.escalate_with_model`); that raised level is not stored separately, so a PR
can read "HIGH" on GitHub and "low" here. It never goes the other way.

## 5. Benchmarks

Static: `IDO-FE/src/trustBenchmarks.json`. Each row names its result file (`source`) and
the path inside it; `tests/unit/test_trust_benchmarks.py` fails if any value differs
from the file. Martian Code Review Bench shows "Run pending" until a real result
(`eval/results/martian/*-real/martian.json`, see `docs/benchmark-martian.md`) is
committed; the same test then fails until the JSON shows it with its source.

To update after a new committed run: change the values in the JSON, run
`uv run pytest -q tests/unit/test_trust_benchmarks.py`.
