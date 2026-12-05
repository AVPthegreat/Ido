# Money and data-loss guard

A specialist reviewer for the bugs that cost money or delete data (APPROVAL.md
P0-3). **Off by default.** Turn it on with `IDO_MONEYGUARD_ENABLED=true`.

## What it does on a PR

1. **Line rules** (deterministic, no model, no cost) run on every changed line
   of the PR, in the static-analysis stage, next to Semgrep. Findings are normal
   static findings (tool `moneyguard`): they are anchored at the exact line,
   stored, fused with matching agent findings and posted inline with
   "Found by Ido money guard (`rule id`, CWE)".
2. **A "Money/data risk" line** on the summary comment:
   - `HIGH`: at least one high-severity money/data finding on the changed lines
   - `LOW`: medium findings only, or the PR touches money or schema code and no
     rule fired
   - `NONE`: no payment, money or migration code changed

   Example: `**Money/data risk: HIGH** · 3 money/data finding(s) on changed lines: Migration drops a column (data is lost) (`alembic/versions/7c1d.py:5`); ...`.
   The level is also stored on `reviews.models.money_risk` and in the
   `money_guard_completed` audit event.
3. **A focused model pass** only on PRs that touch money or schema code (risk not
   `NONE`):
   - multi pipeline: an extra specialist, role `money`, on the security agent's
     model (one extra call). Its findings go through G0, the verifier and the
     judge like any other. Posted ones can raise the risk level and are counted
     in the summary line ("The money reviewer added N finding(s)").
   - single pipeline: the reviewer prompt gets a money checklist
     (`llm/prompts/money_addendum.md`, version `money-v1`); no extra call.
   - `IDO_MONEYGUARD_MODEL_PASS=false` keeps the rules and the risk line and
     skips the model pass.

The guard never fails a review: a crash is audited as `money_guard_failed` and
the review goes on without it.

## What the rules cover

Rules live in `src/ido/static_analysis/rules/money/moneyguard.yml` (a
sub-folder, so the Semgrep runner never loads them). They are run by
`ido.moneyguard.rules`, a small pure-Python engine: regex on the statement that
starts on a changed line, plus file-level and nearby-line conditions
(`file_requires`, `file_unless`, `near_requires`, `near_unless`) and the
enclosing function (`downgrade` / `down` are ignored). Tests are excluded.

| Rule | Severity | Catches |
|---|---|---|
| `webhook-no-signature` | high | Razorpay / Stripe / PayPal webhook handler with no signature check in the file |
| `webhook-no-idempotency` | high | Payment-success webhook that never stores or checks the event id (or paid status) |
| `charge-retry-no-idempotency-key` | high | Charge / order / payout / transfer created in a retry loop without an idempotency key |
| `non-atomic-balance-update` | high | `x.balance -= ...` / `x.seats_left -= 1` style read-modify-write without a row lock or atomic UPDATE |
| `float-for-money` | medium | `float(amount)`, `parseFloat(price)`, `Column(Float)` / `FloatField` / Prisma `Float` / SQL `FLOAT` on money names |
| `float-cents-truncation` | medium | `int(total * 100)` / `Math.floor(price * 100)` |
| `float-rounding` | medium | `round(subtotal * rate, 2)`, `parseFloat(x.toFixed(2))` with no Decimal library in the file |
| `refund-no-ownership-check` | high | Refund call in a request handler with no ownership or admin check nearby |
| `endpoint-no-auth` | high | Route on a money/admin path (refund, payout, wallet, admin, ...) with no auth decorator, dependency or middleware |
| `migration-drop-column` / `migration-drop-table` | high | Alembic, Django, Prisma SQL, raw SQL, knex, Rails: drop column / table, TRUNCATE, `DELETE FROM` without WHERE |
| `migration-rename` | medium | Column or table rename (breaks the code still running during deploy) |
| `migration-type-narrowing` / `migration-type-change` | high / medium | Type changed to a smaller type / any type change |
| `migration-not-null-no-default` | high | NOT NULL column added to an existing table without a server default |
| `migration-set-not-null` | medium | Existing column made NOT NULL with no backfill in the migration |
| `prisma-accept-data-loss` | high | `prisma db push --accept-data-loss` in scripts |

Everything that needs judgement (two writes not in one transaction, refund above
the captured amount, paise vs rupees, mixed currencies) is left to the model pass.

## Eval

```
uv run python -m ido.moneyguard.eval                      # main set, 50 cases
uv run python -m ido.moneyguard.eval --dataset eval/datasets/moneyguard_holdout
uv run python -m ido.moneyguard.eval --json eval/results/moneyguard/latest.json \
    --min-recall 0.9 --max-false-alarm 0.1                # exit 1 below the bar
```

Static rules only: no model call, no network.

| Set | Cases | Recall | False-alarm rate | Risk level right |
|---|---|---|---|---|
| `eval/datasets/moneyguard` (31 positive, 19 clean) | 50 | 100% (34/34) | 0% (0/19) | 100% |
| `eval/datasets/moneyguard_holdout` (6 positive, 4 clean) | 10 | 71% (5/7) | 0% (0/4) | 80% |

Read these numbers honestly:

- **Every case was written by us** (original code, no copied repos), and the
  main set was labelled with the rules in view. It is a regression set that
  proves each rule works and stays quiet on the matching clean code. It is
  **not** an independent benchmark.
- The **held-out set** was written after the rules were frozen and was not
  used to tune them. Its two misses are known gaps: NestJS `@Post()` routes are
  not recognised as request handlers for the refund rule, and MySQL
  `MODIFY ... DECIMAL(8, 0)` is reported only as a medium "type change", not as
  narrowing.
- The APPROVAL.md target (recall on 30-50 real public PRs reverted for double
  charges or data loss, against PR-Agent and CodeRabbit) is **not done yet**.

## Files

- `src/ido/moneyguard/rules.py`: rule loading and the line engine
- `src/ido/moneyguard/guard.py`: `run_moneyguard()`, `MoneyRisk`, risk grading
- `src/ido/moneyguard/model.py`: the money specialist focus and reviewer addendum
- `src/ido/moneyguard/eval.py`: eval runner
- `src/ido/static_analysis/stage.py`: where the guard runs (`_run_moneyguard`)
- `tests/unit/test_moneyguard.py`, `tests/integration/test_moneyguard_pipeline.py`

## Try it in 5 minutes

```
uv sync
uv run python -m ido.moneyguard.eval
uv run pytest -q tests/unit/test_moneyguard.py tests/integration/test_moneyguard_pipeline.py
```

The integration test is the demo: a PR adding a Razorpay webhook without a
signature or idempotency check, plus an Alembic migration that drops a column,
gets three inline comments at the exact lines and "Money/data risk: HIGH" on the
summary (fake LLM, fake GitHub). On a real install set
`IDO_MONEYGUARD_ENABLED=true` on the worker and open such a PR.
