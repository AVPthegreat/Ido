# Money and data-loss guard

A specialist reviewer for the bugs that cost money or delete data (APPROVAL.md
P0-3). **Off by default.** Turn it on with `IDO_MONEYGUARD_ENABLED=true`.

## What it does on a PR

1. **Line rules** (deterministic, no model, no cost) run on every changed line
   of the PR, in the static-analysis stage, next to Semgrep. Findings are
   static findings (tool `moneyguard`), anchored at the exact line and stored.
   What happens next depends on the rule's confidence (column "Trust" below):
   - **HIGH-confidence rules** (drop column, retry without idempotency key, ...)
     are trusted like Semgrep: fused with matching agent findings and posted
     inline with "Found by Ido money guard (`rule id`, CWE)", skipping the
     verifier.
   - **Every other rule** (name-based heuristics: float money, read-modify-write,
     webhooks, refunds, endpoint auth, ...) produces a *candidate*. In the multi
     pipeline (the default) the candidate joins the agents' drafts and goes
     through G0, the G2 verifier and the judge; it posts only if they keep it.
     The single pipeline has no verifier, so candidates are stored rejected
     (check `verifier_required`) and shown to the reviewer as static hints only.
     The same happens in multi when no AI review runs (static-only).
2. **A "Money/data risk" line** on the summary comment:
   - `HIGH`: at least one high-severity trusted finding on the changed lines,
     or a high-severity finding the verifier confirmed
   - `INCOMPLETE (N file(s) not checked)`: not HIGH, and at least one file was
     not checked (time budget or size limit). The guard never says `NONE` or
     `LOW` about a PR it did not fully read (review round 3).
   - `LOW`: other findings or candidates, or the PR touches money or schema
     code and no rule fired
   - `NONE`: no payment, money or migration code changed. Money words in
     documentation files (`.md`, `.markdown`, `.mdx`, `.rst`, `.adoc`,
     `.asciidoc`) do not count: a README saying "every amount is in paise" is
     prose, not code. A migration stays a migration whatever its extension,
     and `requirements.txt` adding a payment SDK still counts.

   Example: `**Money/data risk: HIGH** · 1 money/data finding(s) on changed lines: Migration drops a column (data is lost) (`alembic/versions/7c1d.py:5`). 2 possible money/data issue(s) from lower-confidence rules went to the verifier. The money review confirmed 3 finding(s).`
   The line is trusted text: rule titles go through `one_line()` and PR paths
   through `code_span()` (`ido.github.sanitize`), so a path with backticks,
   newlines or `@org/team` in it cannot break out of its code span or ping
   anyone. The level is also stored on `reviews.models.money_risk` and in the
   `money_guard_completed` audit event.
3. **A focused model pass** only on PRs that touch money or schema code (risk not
   `NONE`):
   - multi pipeline: an extra specialist, role `money`, on the security agent's
     model (one extra call). Its findings go through G0, the verifier and the
     judge like any other. Posted ones (and confirmed guard candidates) can
     raise the risk level and are counted in the summary line ("The money
     review confirmed N finding(s)").
   - single pipeline: the reviewer prompt gets a money checklist
     (`llm/prompts/money_addendum.md`, version `money-v1`); no extra call.
   - `IDO_MONEYGUARD_MODEL_PASS=false` keeps the rules and the risk line and
     skips the model pass.

The guard never fails a review: a crash is audited as `money_guard_failed` and
the review goes on without it.

## Cost bounds

The line rules must stay cheap on any PR, including a 300 KB minified bundle:

- Every rule regex runs in linear time: bounded gaps (`[^\n]{0,160}?`),
  possessive / atomic groups, keyword lookaheads; no
  `[^\n]*\w*(kw)\w*[^\n]*` shapes. `tests/unit/test_moneyguard_review_fixes.py`
  runs every rule on ten adversarial 100 KB lines (each under 0.5 s) and a
  300 KB minified line through the whole guard (under 1 s).
  Review round 2: no negated class is unbounded (`[^)]*` became
  `[^)\n]{0,200}`, a test fails on any new one), and
  `tests/unit/test_moneyguard_round2.py` times every regex of every rule
  against a generated worst-case corpus built from that regex's own literals,
  and runs the whole guard on a 1 MB hostile PR (it must end within the budget
  + 0.5 s). The 450 KB `APIRouter(` probe went from 56 s to 1.5 s.
- Whole-file conditions (`file_requires` / `file_unless`) read at most
  `static_max_file_bytes` of code, one pattern at a time, with the deadline
  checked before each.
- Files the chunker never reviews (`review.chunking.skip_reason`: vendored and
  build dirs, generated files and markers, minified files) are skipped
  **unless** they are a migration (or `.prisma`), or a money file a rule
  applies to: those ignore `skip_reason` entirely (review round 4: a
  `-- DO NOT EDIT` header, or one added line over 1,000 characters, hid a
  `DROP TABLE`). Lockfiles are always skipped (no rule can fire there).
- Head files over `IDO_STATIC_MAX_FILE_BYTES` (512 KB) are not scanned and
  count as not checked. A changed line over 2 KB is scanned in 2 KB windows
  that overlap by 256 characters when the file is a migration; in any other
  file it counts as not checked (minified code would only give false
  alarms), so the level is `INCOMPLETE` unless something HIGH was found and
  the line says "N file(s) have changed lines over 2048 characters that were
  not checked". Context lines are cut to 2 KB.
- `IDO_MONEYGUARD_TIME_BUDGET_S` (default 5 s) caps the whole run. When it is
  reached the guard stops, keeps what it found, the level becomes
  `INCOMPLETE (N file(s) not checked)` unless something HIGH was already
  found, and the line says "Stopped at the 5 s time budget; N file(s) not
  checked" (also in the tool run's `error` field).
- Files are scanned in priority order (review round 3): migrations (and
  `.prisma`) first, then files with money words in the path or changed lines,
  then the rest. A big early file can no longer use up the budget before the
  migration is checked.
- The same-migration repo check (below) shares the budget: it lists the
  migration's folder and reads at most 200 other migrations, each with a 2 s
  request timeout. The clock is checked before **every** listing and read
  (review round 4), and at most 20 folders are listed per PR
  (`MAX_REPO_FOLDERS`); past the deadline or the cap it gives up and keeps
  the finding HIGH, so at most one 2 s call runs past the budget.

## What the rules cover

Rules live in `src/ido/static_analysis/rules/money/moneyguard.yml` (a
sub-folder, so the Semgrep runner never loads them). They are run by
`ido.moneyguard.rules`, a small pure-Python engine: regex on the statement that
starts on a changed line, plus file-level and nearby-line conditions
(`file_requires`, `file_unless`, `near_requires`, `near_unless`) and the
enclosing function. Migration rules (`skip_scopes: migration_reverse`) skip
only the framework's **exact** reverse step (`ido.moneyguard.reverse`):

| Framework | Reverse step | Not a reverse step (scanned) |
|---|---|---|
| Alembic | module-level `downgrade()` when the file also has `upgrade()` | a `downgrade()` alone; a helper named `backwards`, `rollback`, `revert`, ...; `upgrade = downgrade`; `downgrade` named anywhere else (`for f in (downgrade,): f()`, `sys.modules[__name__].downgrade`, `globals()["downgrade"]`); a decorated `downgrade` |
| Django | the module-level function passed as `RunPython`'s second argument or `reverse_code=`, found with the AST | a forward function named `reverse_legacy`; a function also named anywhere else (`RunPython(functools.partial(f), f)`, `g = f; RunPython(g, f)`, `RunPython(*[f])`), decorated, or defined twice; a file that does not parse |
| Knex / Sequelize | top-level `exports.down`, `export function down`, or `down:` / `async down(` in `module.exports`, when the file also defines `up` | `down` with no `up`; a nested function or variable called `down`; `down` named on any other line (`exports.up = exports.down`, `exports.down(knex)`, `exports["down"]`); `up` named on more than one line (a rebound `exports.up`) |
| Rails | `def down` in an `ActiveRecord::Migration` that also has `def up` | `def down` with no `def up`; `up` calling `down`, `alias_method :up, :down`, or any other `down` / `up` in the code |

The rule since review round 5: a function is reverse-only when its name is
referenced **nowhere** in the file except its own definition and the
framework's reverse slot, and the forward name (`upgrade`, `up`,
`exports.up`) is never rebound. Comments do not count; strings do for `down`
and Python names (`exports["down"]`, `getattr(m, "downgrade")`). When in
doubt the step is treated as forward, so the drop is reported.

### What counts as a migration

A file is a migration when its **path** matches `defaults.migration_paths`
(`alembic/versions/`, `migrations/`, `migrate/`, `db/migrate/`,
`prisma/migrations/`, any `.sql`, Flyway `V<n>__*.sql`) or ends in `.prisma`,
**or** when its **content** matches one of `defaults.migration_markers`
(review round 5), whatever folder it is in:

| Framework | Marker (case-sensitive) |
|---|---|
| Alembic | `from alembic import op` (also `from alembic import context, op`), or `op.drop_...(` |
| Django | `migrations.Migration` |
| Knex | `exports.up =` / `exports.down =` **and** `knex.schema` |
| Rails | `ActiveRecord::Migration` |
| Liquibase (XML, YAML, JSON) | `databaseChangeLog`; the drop / rename rules also match `<dropTable>`, `- dropTable:`, `"dropTable":` (and `dropColumn`, `renameColumn`, `renameTable`) |
| goose | `-- +goose Up` (SQL), `goose.AddMigration(...)` (Go) |
| Flyway | the file name `V<n>__*.sql` (`V1_2__x.sql`, `V3.1__x.sql`) |

The guard reads the markers in the patch first (for the scan order), then in
the full head file, so a marker outside the changed hunks still counts. A
`.xml`, `.yaml` / `.yml` or `.json` file no rule applies to by path is read
for that reason; a lockfile never is. For a migration found by content only,
the same-migration repo check reads **every** other file in its folder (it
cannot tell its siblings apart by path), and anything it cannot read keeps
the finding HIGH.

**Not supported** (no marker; scanned only if the path matches): raw SQL run
from plain code outside a migration folder (`cur.execute("DROP TABLE ...")`
in `schema/0009_drop.py`); Flyway Java / Kotlin migrations; golang-migrate
`.go` files and goose Go files without `goose.AddMigration`; Sequelize and
TypeORM migrations outside a `migrations/` folder; Ecto, Doctrine, EF Core,
Laravel, Diesel outside their default folders. Reverse steps are not resolved
for Liquibase `<rollback>`, goose `-- +goose Down` / the Go down function, or
SQL `*.down.sql` files, so a drop there is reported (a false alarm, never a
hidden drop).

Name patterns are refused by the rule loader (review round 4: `reverse\w*`
hid a forward `DROP TABLE`). Tests, fixtures and
prose files are excluded. Prose is matched **by extension only**
(`defaults.doc_paths`: `.md`, `.mdx`, `.markdown`, `.rst`, `.txt`, `.adoc`,
`.asciidoc`); a `.py` or `.sh` file under `docs/` is code and is scanned.

### Exceptions demote, never suppress

Ted's rule (review round 3): **an exception may DEMOTE a finding (to MEDIUM,
through the verifier), never SUPPRESS it.** A hidden data-loss bug is worse
than a noisy one. A demoted finding has severity and confidence MEDIUM, so the
multi pipeline sends it to G0, the G2 verifier and the judge, and the single
pipeline stores it unposted as a hint. Its message ends with "Demoted to the
verifier: <why>". The rule file expresses this with `demote_unless`; the risk
object counts them (`demoted`).

A condition that *is* the fix (an idempotency key in code, a signature check)
still means "no finding": that is the rule not matching, not an exception.

| Exception | Demotes when | Never counts |
|---|---|---|
| Same-migration object (`created.py`) | the table/column is created on an added line **before** the hit, in the **same function** of the **same file** (module level for SQL and Django operation lists), with the **same schema**, the statement names **one** object, and **no other migration in the repo** names it (the guard lists the migration's folder at the PR head) | a re-add after the drop; `CREATE TABLE IF NOT EXISTS`, `createTableIfNotExists`, `if_not_exists=True`, `ADD COLUMN IF NOT EXISTS`; a creation in a string or comment (`"op.create_table(...)"`, SQL in `op.execute`); a creation in another migration file, in `downgrade`/`down` or a `*.down.sql`; `staging.payments` vs `public.payments` (or vs bare `payments`); `DROP TABLE tmp, payments`; no repo listing, a failed read, more than 200 migrations, more than 20 folders listed, the deadline, or a folder-per-migration layout (Prisma `prisma/migrations/<ts>_x/migration.sql`, Diesel `<ts>_x/up.sql`: the folder holds no other migration, so the guard cannot tell) — unknown means HIGH |
| Razorpay receipt (`charge-retry-no-idempotency-key`) | a `receipt` key is in the retried call itself or in the dict passed to it, the call is `.order(s).create(` and not Stripe, and the file's code says `razorpay`. Razorpay does not reject a second order with the same receipt, so this is a hint, not a fix | `receipt =` anywhere else in the function; a receipt on a Stripe call; `razorpay` only in a comment |
| Decimal (`float-cents-truncation`, `float-rounding`) | `Decimal`, `DecimalField`, `Numeric(` or a decimal JS library appears in the code of the **same function** | Decimal in another function or class of the file; the word in a string or comment |

The idempotency-key search of `charge-retry-no-idempotency-key` reads the whole
enclosing function and the assignment of every variable passed bare to the
call (`opts`, `headers`), with **string contents and comments stripped**: a log
line or comment naming `idempotency_key` is not a key. A string that is one
key-like token (`"Idempotency-Key"`, `"PayPal-Request-Id"`) is kept: that is a
header name. A key in *another* function does not count. A `payment.capture`
is not matched (a second capture is rejected, never charged twice).

Trust: **trusted** = HIGH-confidence rule, posted without the verifier;
**verifier** = candidate, posted only if G2 and the judge keep it.

| Rule | Severity | Trust | Catches |
|---|---|---|---|
| `webhook-no-signature` | high | verifier | Razorpay / Stripe / PayPal webhook handler with no signature check in the file |
| `webhook-no-idempotency` | high | verifier | Payment-success webhook that never stores or checks the event id (or paid status) |
| `charge-retry-no-idempotency-key` | high | trusted (demoted with a Razorpay receipt) | Charge / order / payout / transfer created in a retry loop without an idempotency key |
| `non-atomic-balance-update` | high | verifier | `x.balance -= ...` / `x.seats_left -= 1` style read-modify-write without a row lock or atomic UPDATE (not `points`; `.update(` alone is not a DB write) |
| `non-atomic-points-update` | high | verifier | the same for `x.points`, only in files about redemption, rewards, loyalty, vouchers, cashback or wallets (a game score is not money) |
| `float-for-money` | medium | verifier | `float(amount)`, `parseFloat(price)`, `Column(Float)` / `FloatField` / Prisma `Float` / SQL `FLOAT` on money names |
| `float-cents-truncation` | medium | trusted (demoted with Decimal in the function) | `int(total * 100)` / `Math.floor(price * 100)` |
| `float-rounding` | medium | verifier | `round(subtotal * rate, 2)`, `parseFloat(x.toFixed(2))` |
| `refund-no-ownership-check` | high | verifier | Refund call in a request handler with no ownership or admin check nearby |
| `endpoint-no-auth` | high | verifier | Route on a money/admin path (refund, payout, wallet, admin, ...) with no auth decorator, dependency or middleware |
| `migration-drop-column` / `migration-drop-table` | high | trusted | Alembic, Django, Prisma SQL, raw SQL, knex, Rails: drop column / table, TRUNCATE, `DELETE FROM` without WHERE |
| `migration-rename` | medium | trusted | Column or table rename (breaks the code still running during deploy) |
| `migration-type-narrowing` / `migration-type-change` | high / medium | verifier | Type changed to a smaller type / any type change |
| `migration-not-null-no-default` | high | trusted | NOT NULL column added to an existing table without a server default |
| `migration-set-not-null` | medium | verifier | Existing column made NOT NULL with no backfill in the migration |
| `prisma-accept-data-loss` | high | trusted | `prisma db push --accept-data-loss` in scripts |

The three float rules also need **money context**: one of price, amount,
paise, cents, balance, charge, refund, invoice, payment, wallet, currency (and
a few more: `defaults.money_context` in the rule file) somewhere in the file's
code. `total`, `cost`, `fee`, `tax`, `fare`, `gst` and `vat` only count as
money names as a whole word or after `_` (`order_total` yes, `total_time`,
`totalHeight`, `total_loss` no).

Everything that needs judgement (two writes not in one transaction, refund above
the captured amount, paise vs rupees, mixed currencies) is left to the model pass.

## Eval

```
uv run python -m ido.moneyguard.eval                      # main set, 99 cases
uv run python -m ido.moneyguard.eval --dataset eval/datasets/moneyguard_holdout
uv run python -m ido.moneyguard.eval --json eval/results/moneyguard/latest.json \
    --min-recall 0.9 --max-false-alarm 0.1                # exit 1 below the bar
```

Static rules only: no model call, no network.

| Set | Cases | Recall | False-alarm rate | Posted without verifier | Risk level right |
|---|---|---|---|---|---|
| `eval/datasets/moneyguard` (59 positive, 40 clean) | 99 | 100% (62/62) | 12.5% (5/40) | 2/40 | 99.0% |
| `eval/datasets/moneyguard_holdout` (6 positive, 4 clean) | 10 | 71% (5/7) | 0% (0/4) | 0/4 | 80% |

"Risk level right" compares the level the guard would give if the verifier
confirmed every candidate (the eval makes no model calls).

**Before / after the PR #41 review fixes** (rules-v1 vs rules-v2). The five
review snippets were added as clean cases n23-n27 before the fix; the holdout
was not touched and was not used to tune anything.

| Set | Recall before | Recall after | False alarms before | False alarms after |
|---|---|---|---|---|
| main (55 cases) | 100% (34/34) | 100% (34/34) | 20.8% (5/24), all posted as trusted | 0% (0/24) |
| holdout (10 cases) | 71.4% (5/7) | 71.4% (5/7) | 0% (0/4) | 0% (0/4) |

**Before / after review round 2** (the 11 review false positives added as
clean cases n28-n38, plus positives p32-p35 that the new exceptions must not
hide; holdout untouched):

| Set | Recall before | Recall after | False alarms before | False alarms after |
|---|---|---|---|---|
| main (70 cases) | 97.4% (37/38) | 100% (38/38) | 31.4% (11/35), 10 posted as trusted | 0% (0/35) |
| holdout (10 cases) | 71.4% (5/7) | 71.4% (5/7) | 0% (0/4) | 0% (0/4) |

**Before / after review round 3** (Ted's rule: exceptions demote, never
suppress). Ten new positives p36-p45, one per way the round 2 exceptions hid a
real bug; the old code misses all ten. Holdout untouched.

| Set | Recall before | Recall after | False alarms before | False alarms after |
|---|---|---|---|---|
| main (80 cases) | 79.2% (38/48) | 100% (48/48) | 0% (0/35) | 14.3% (5/35), 2 posted as trusted |
| holdout (10 cases) | 71.4% (5/7) | 71.4% (5/7) | 0% (0/4) | 0% (0/4) |

**Before / after review round 4** (no silent suppression anywhere). Seven
new positives p46-p52, one per hole the final check found (a forward Django
function named `reverse_legacy`, a `-- DO NOT EDIT` header, a 1,200-character
comment line, a `DROP` past the 2 KB line cap, a Prisma create-then-drop, an
`@generated` header on a money file, an Alembic helper named `backwards()`
called from `upgrade()`), plus clean cases n39-n41 (real reverse steps:
Django `reverse_code`, Knex `exports.down`, Rails `def down`). Holdout
untouched.

| Set | Recall before | Recall after | False alarms before | False alarms after |
|---|---|---|---|---|
| main (90 cases) | 89.1% (49/55) | 100% (55/55) | 15.8% (6/38), 3 posted as trusted | 13.2% (5/38), 2 posted as trusted |
| holdout (10 cases) | 71.4% (5/7) | 71.4% (5/7) | 0% (0/4) | 0% (0/4) |

The round 3 code misses six of the seven and demotes p50 to MEDIUM (risk
"low" instead of "high"). It also flagged n39: its name pattern did not know
`drop_ledger` was the `reverse_code`, which the AST check now resolves.
Risk-level accuracy went from 90.0% to 98.9%.

**Before / after review round 5** (a reverse step the forward step runs;
migrations found by content). Seven new positives: p53-p56, one per way a
"reverse" step ran forward (Alembic `upgrade = downgrade`, Django
`RunPython(functools.partial(f), f)`, Knex `exports.up = exports.down`, Rails
`def up; down; end`), and p57-p59, a migration outside any migration folder
(Alembic in `db/changes/`, a Liquibase XML changelog, a goose Go migration).
Clean cases n42 (Knex `exports.down = async function down(knex)`) and n43 (an
Alembic migration found by content, drop in `downgrade()`). Holdout untouched.

| Set | Recall before | Recall after | False alarms before | False alarms after |
|---|---|---|---|---|
| main (99 cases) | 88.7% (55/62) | 100% (62/62) | 12.5% (5/40), 2 posted as trusted | 12.5% (5/40), 2 posted as trusted |
| holdout (10 cases) | 71.4% (5/7) | 71.4% (5/7) | 0% (0/4) | 0% (0/4) |

The round 4 code misses all seven (risk "low" for each); risk-level accuracy
went from 91.9% to 99.0%. Tests: `tests/unit/test_moneyguard_round5.py`.

`tests/unit/test_moneyguard_round4.py` holds one property test: for every
exception path (each `demote_unless` entry and each `skip_scopes` rule, read
from the rule file, plus the guard's own: same-migration demotion, every
"cannot tell" of the repo check, each kind of `skip_reason`, long lines, the
size and time bounds), a real drop or money bug under that exception still
produces a finding (HIGH, or a demoted MEDIUM; HIGH for "cannot tell"), or for
a cost bound the INCOMPLETE level. Never nothing. A new exception with no case
fails the test.

The false alarms are the price of the rule, on purpose: n29 (Razorpay
receipt), n35 and n37 (objects created and changed in the same migration) are
now demoted verifier candidates instead of being hidden; n28 (`int(amount *
100)` where `amount` is a `DecimalField` declared in the model class, not in
the function) and n34 (a column added by one migration of the PR and dropped
by another) are posted as trusted HIGH, because a per-function / same-function
check cannot prove them safe. The eval gate is now false alarms <= 15% and
trusted false alarms <= 2 (`tests/unit/test_moneyguard.py`).

One expectation changed in round 2: p31 (loyalty points redeemed with read-modify-write)
is now found by the new `non-atomic-points-update` rule instead of
`non-atomic-balance-update`, which no longer matches `points`.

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
- `src/ido/moneyguard/guard.py`: `run_moneyguard()`, `MoneyRisk`, risk grading,
  scan order, demotion and the repo check
- `src/ido/moneyguard/created.py`: same-migration creations and drop targets
- `src/ido/moneyguard/reverse.py`: the exact framework reverse steps
- `src/ido/moneyguard/codeview.py`: code-only view (strings and comments blanked)
- `src/ido/moneyguard/model.py`: the money specialist focus and reviewer addendum
- `src/ido/moneyguard/eval.py`: eval runner
- `src/ido/static_analysis/stage.py`: where the guard runs (`_run_moneyguard`)
- `src/ido/static_analysis/fusion.py`: trusted findings vs verifier candidates
  (`candidate_drafts`, `unverified_candidates`)
- `src/ido/moneyguard/created.py`: tables and columns the PR creates itself
- `tests/unit/test_moneyguard.py`, `tests/unit/test_moneyguard_review_fixes.py`,
  `tests/unit/test_moneyguard_round2.py` ... `test_moneyguard_round5.py`,
  `tests/integration/test_moneyguard_pipeline.py`

## Try it in 5 minutes

```
uv sync
uv run python -m ido.moneyguard.eval
uv run pytest -q tests/unit/test_moneyguard.py tests/unit/test_moneyguard_review_fixes.py \
    tests/unit/test_moneyguard_round2.py \
    tests/integration/test_moneyguard_pipeline.py
```

The integration test is the demo: a PR adding a Razorpay webhook without a
signature or idempotency check, plus an Alembic migration that drops a column.
In the multi pipeline (the default) the drop column posts as a trusted finding,
the two webhook candidates post once the (fake) verifier confirms them, all at
the exact lines, and the summary says "Money/data risk: HIGH". When the
verifier rejects them, only the drop column posts. On a real install set
`IDO_MONEYGUARD_ENABLED=true` on the worker and open such a PR.
