# Demo day kit: `kirana-shop` and four PRs

Everything the 90-second demo needs, runnable offline. The runbook (live
switch-on, script, fallbacks, what not to claim) is
[docs/DEMO_DAY_RUNBOOK.md](../../docs/DEMO_DAY_RUNBOOK.md).

```
timeout 120 uv run ido demo-day            # all four, offline, canned model, fake GitHub
timeout 120 uv run ido demo-day --check    # exit 1 if the output drifted from expected/
```

| Path | What |
|---|---|
| `repo/` | the sample repository on `main`: cart maths (`shop/cart.py`), reports (`shop/reports.py`), orders, an Alembic migration, a browser cart (`web/cart.js`), tests, `.ido.yml` (proof and prodfix opted in) |
| `prs/a-bulk-discount.patch` | (a) the tiers become a table and `>=` becomes `>`: 10 units get no discount. Proven by a failing test |
| `prs/b-razorpay-webhook.patch` | (b) a Razorpay webhook with no idempotency or signature check + a migration that drops `users.legacy_wallet_balance`. Money/data risk HIGH |
| `prs/c-rename-docs.patch` | (c) `orders_on` renamed to `orders_for_day` + a README section on prices. One "nothing found" line and the receipt |
| `prs/d-production-error.json` | (d) the production error: `ZeroDivisionError` at `shop/reports.py:11` on a day with no orders. A proven fix PR, merged after CI |
| `expected/{a,b,c,d}.md` | the offline run's output for each, as GitHub receives it (finding/incident ids numbered, timings and host sandbox layers blanked) |

The canned model answers for each PR (the finding, the proof test, the fix)
are in `src/ido/demo/demo_day.py`; everything after them is the real
pipeline. The sample repository's own tests: `cd repo && python -m pytest -q tests`.
