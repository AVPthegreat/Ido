# Demo day runbook (12 Dec 2026)

The kit for the 90-second live part (APPROVAL.md P0-6). Rehearsal on 11 Dec only rehearses: every
input, every expected output and the offline fallback already exist.

| What | Where |
|---|---|
| Sample repository (`kirana-shop`: Python + one JS file) | `examples/demo-day/repo/` |
| The four PRs | `examples/demo-day/prs/` (a, b, c are patches; d is a production error event) |
| What Ido must show for each | `examples/demo-day/expected/{a,b,c,d}.md` |
| Offline end-to-end run | `uv run ido demo-day` (or `uv run python scripts/demo_day.py`) |
| CI guard | `tests/integration/test_demo_day.py` (all four, under 60 s, outputs asserted) |
| Older scripts this builds on | `docs/DEMO_SCRIPT.md` (5-7 min video), `docs/PRODFIX_DEMO.md` (prodfix detail), `docs/VIVA_PREP.md` (judge questions) |

| PR | What it plants | What the audience sees |
|---|---|---|
| (a) `Cart: table-driven bulk discount tiers` | `qty > min_units` instead of `>=`: 10 units get no discount | inline comment `✅ PROVEN`, with the failing test and the commands to run it; check run red, titled `Ido: 1 issue, 1 proven` once the proof job is done |
| (b) `Payments: Razorpay webhook + drop legacy wallet column` | webhook with no idempotency and no signature check; migration `drop_column` | `**Money/data risk: HIGH**`, 3 inline comments on the exact lines; check run red (`Ido: 3 issues, 0 proven`: these findings come from the money guard and the verifier, not from a failing test) |
| (c) `Rename orders_on to orders_for_day, document prices` | nothing (rename of a non-money helper + a README section) | `✅ Ido found nothing worth your time in this PR.`, `**Money/data risk: NONE**`, and the receipt; check run green |
| (d) production `ZeroDivisionError` in `shop/reports.py:11` | a day with no orders | a fix PR with a regression test that failed before and passes after, every gate listed, merged by Ido once CI is green, one-click revert |

## 1. Offline run (any laptop, no network, no key)

```bash
timeout 120 uv run ido demo-day                  # all four, about 2 s after start-up
timeout 120 uv run ido demo-day --only a,d       # a subset
timeout 120 uv run ido demo-day --check          # exit 1 if the output drifted from expected/
timeout 120 uv run ido demo-day --out /tmp/ido-demo-day.txt   # keep the transcript
```

It prints every comment exactly as GitHub receives it (raw markdown), the summary with the receipt,
the check run (name, conclusion, title, text), the proof job result and the timings.

- **Real**: the multi pipeline (triage, specialists, G0 gate, G2 verifier, judge), the money
  guard's line rules, rendering and the render guard, receipt, check run, the proof job (the test
  runs in Ido's Landlock + seccomp jail on the head, then on the base), the prodfix diagnosis,
  sandbox proof, scoring, gates, PR text and merge decision, the database rows and the audit trail.
- **Canned**: every model answer (`FakeLLM`, model shown as `canned-demo (offline, no API calls)`,
  cost `$0.000`) and GitHub (`FakeGitHubClient`: records every call, sends nothing). Semgrep is
  off so the output is identical on every machine.
- Without the jail (Linux older than 6.12, or no Landlock ABI 6) the run says so in a `NOTE:`
  line: (a) is posted but not PROVEN and (d) opens its PR but never merges. That is the safety
  story, not a crash; the CI test skips only the PROVEN/merge assertions in that case.
- After a deliberate change to the pipeline's wording, check the diff, then refresh with
  `uv run ido demo-day --write-expected`.

`ido demo-day --live` runs nothing (exit 2). The live demo is the checklist below.

## 2. Live switch-on checklist (rehearsal, 11 Dec)

**Where.** Use the dev server or a separate Ido stack whose GitHub App is installed **only on the
demo repositories**. Never the live Ido without the founder's yes (APPROVAL.md section 5): the
money guard and the check run are **server-wide** switches (every installed repository gets them),
while proof and prodfix also need a per-repository opt-in. Never use the old `ido-demo` repository
PRs #1-#3.

**Repositories.** Two new private repositories from `examples/demo-day/repo/`:

1. `<org>/kirana-shop` (PRs a, b, c). Push `repo/` as `main`; `.ido.yml` already has `proof: true`.
2. `<org>/kirana-shop-prod` (PR d), the same tree plus a CI workflow named `test` that runs
   `python -m pytest -q tests` (copy `examples/prodfix-demo/.github/workflows/ci.yml`).
   Its `.ido.yml` already has `prodfix.auto_merge: true` and `required_checks: ["test"]`.

Prepare the PR branches (`IDO_CHECKOUT` = your Ido checkout) without opening the PRs yet:

```bash
for p in a-bulk-discount b-razorpay-webhook c-rename-docs; do
  git checkout -q main && git checkout -q -b demo/$p
  git apply "$IDO_CHECKOUT/examples/demo-day/prs/$p.patch" && git add -A && git commit -qm "$p"
  git push -q origin demo/$p
done
git checkout -q main
```

Switch on, **one at a time, in this order**, and verify each before the next. Each setting goes into
the server's env file, then `docker compose ... up -d` (DEPLOY.md section 4). Keep the cost caps
at their defaults (`IDO_MAX_USD_PER_RUN=0.50`, `IDO_MAX_USD_PER_DAY=2.00`).

| # | Setting | Verify (before the next step) |
|---|---|---|
| 0 | baseline, nothing new on | `curl -s https://<host>/readyz` (postgres ok, redis ok, llm configured); `ido check-config` shows `pipeline = multi`, `proof.enabled = False`; a throwaway PR on `kirana-shop` gets a normal review within a minute |
| 1 | `IDO_CHECK_RUN_ENABLED=true`, `IDO_CHECK_RUN_FAIL_ON=high`, and the App's **Checks: read and write** permission (accept it on the installation) | push to the throwaway PR: the checks list shows **Ido** with a title like `Ido: no issues`; the audit log has `check_run_created` (not `check_run_failed`) |
| 2 | `IDO_MONEYGUARD_ENABLED=true` | open PR (b) in rehearsal: the summary has `**Money/data risk: HIGH**`, at least the three guard comments (migration line 13, webhook line 10 twice; the live model may add more); compare with `expected/b.md` |
| 3 | `IDO_PROOF_ENABLED=true`, start the stack with `--profile proof` (the proof worker) | `ido check-config` prints `proof.queue = proof` and **no** `WARNING`; `/readyz` has no `warnings`; jail check in the proof worker: `python -c "from ido.proof.sandbox import jail_probe; print(jail_probe(True) or 'ok')"` prints `ok`; open PR (a): the comment appears, then within about a minute it is edited to `✅ PROVEN` and the summary says `Proof tests finished: 1 of 1 proven.` |
| 4 | `IDO_PRODFIX_ENABLED=true`, `IDO_PRODFIX_SECRETS_KEY=<random 32+ chars>`, `IDO_PRODFIX_CI_POLL_SECONDS=15`; `alembic upgrade heads`; `ido prodfix keys create <org>/kirana-shop-prod --scheme ido` (secret printed once, never on screen) | `ido prodfix kill-switch status` shows off; send the error event (section 4 below): a PR `Ido prod fix: ZeroDivisionError in shop/reports.py` opens with every gate `pass`, then **Merged by Ido** after CI; compare with `expected/d.md` |
| 5 | dry run of the whole 90 seconds, then reset | close PRs a, b, c and re-open from fresh branches (`demo/a-2`, ...) so the stage run is a first review; for d: close/revert per `docs/PRODFIX_DEMO.md` step 4 |

**Model.** The live run uses the real model. Its answers differ from the canned ones: the offline
`expected/` files show what the *machinery* produces from a given answer, not a promise of the
live wording. Rehearse twice; if PR (a) is not found or not proven twice in a row, lead with the
offline run for (a) and say so.

**Switch off after the demo (same day), in reverse order**, then `docker compose ... up -d`:

1. `ido prodfix kill-switch on` immediately after the stage run, then `ido prodfix keys revoke
   <org>/kirana-shop-prod`, then remove the `IDO_PRODFIX_*` lines.
2. `IDO_PROOF_ENABLED=false`, drop `--profile proof`.
3. `IDO_MONEYGUARD_ENABLED=false`.
4. `IDO_CHECK_RUN_ENABLED=false`.
5. Verify: `ido check-config` shows the defaults; uninstall the App from the demo repositories or
   archive them. Emergency stop at any moment: `IDO_PAUSED=true` + `up -d` (zero posts).

## 3. The 90-second live script

Three tabs: `kirana-shop` pull requests, `kirana-shop-prod` pull requests, the offline transcript
(`/tmp/ido-demo-day.txt`) as the safety net. PRs (a), (b), (c) were opened **2 minutes before** the
slot so their reviews and proofs are finished; you open nothing and wait for nothing on stage
except (d).

| Time | Show | Say |
|---|---|---|
| 0:00 | PR (a), Files changed, the `✅ PROVEN` comment on `shop/cart.py:14` | "Most AI reviewers give you an opinion. Ido gives you proof. This bulk discount starts one unit late. Ido wrote this test, ran it in a sandbox: it fails on this PR and passes on main. The comment has the commands to run it yourself, in a container with no network." |
| 0:20 | PR (a) Checks tab: **Ido** red, `Ido: 1 issue, 1 proven` | "And it is a check, like CI. The same check run is updated when the proof finishes." |
| 0:25 | PR (b), the summary: `Money/data risk: HIGH`, the migration comment | "Payments and data loss get their own guard. This Razorpay webhook never checks the signature, so anyone can mark an order paid, and it has no idempotency check, so a retried delivery is processed twice. This migration drops a wallet-balance column, and that data cannot come back. Exact lines." |
| 0:45 | PR (c), the whole review: "nothing found", money risk NONE, the receipt | "And when your code is fine, Ido stays short and shows the bill: zero findings, cost, model." |
| 0:55 | Send the error (section 4), switch to `kirana-shop-prod` PRs | "Now production. A day with no orders crashes the report." |
| 1:05 | The fix PR: Proof, Confidence, Gates | "Ido found the line and the commit that caused it, wrote a two-line fix and a test that reproduces the crash, proved both in a sandbox, and every gate is green." |
| 1:20 | **Merged by Ido** + the revert link (or the "blocked" gate, read aloud) | "CI green, merged, audited, one click to undo. Auto-merge is off by default and each repository opts in." |

## 4. Sending the production error (stage, PR d)

The `kirana-shop-prod` repository's key and secret are in the operator's shell only (never on
screen, never in this repository). `RELEASE` is the deployed commit (`main`'s head).

```bash
BODY=$(jq -c --arg rel "$RELEASE" '. + {release: $rel}' examples/demo-day/prs/d-production-error.json)
TS=$(date +%s)
SIG=$(printf %s "$TS.$BODY" | openssl dgst -sha256 -hmac "$IDO_ERRORS_SECRET" | sed 's/^.* //')
curl -s -X POST "$IDO_ERRORS_URL" -H "Content-Type: application/json" \
     -H "X-Ido-Timestamp: $TS" -H "X-Ido-Signature: sha256=$SIG" --data-binary "$BODY"
```

`{"status":"duplicate"}` means the incident exists: reset as in `docs/PRODFIX_DEMO.md` step 4.

## 5. Fallback plan

| Problem on stage | Do |
|---|---|
| Wi-Fi, GitHub or the server is down | Play the **recorded video** (record it at the end of the 11 Dec rehearsal, 1080p, two copies: laptop + USB stick). If the video fails too: terminal, `timeout 120 uv run ido demo-day`, scroll the transcript. Say: "model answers canned, everything after them real" |
| A review is late | It was opened 2 minutes before; if still running, show `expected/<x>.md` side by side and come back |
| (a) is posted but not PROVEN | Say it: "the proof did not reproduce live; here is the run where it did" (offline transcript). Never claim PROVEN for a run that was not |
| (d) opens but says "Auto-merge is blocked" | That is the safety story: read the blocking gate aloud, then show the offline run's merge |
| Model cost cap hit | The review still posts static findings (money guard included) with a "static analysis only" note: explain graceful degradation |

## 6. What NOT to claim

Say only what is measured, with its source. Not measured yet (as of 9 Dec):

- **No Martian Code Review Bench score.** The harness exists, the paid run has not happened
  (`docs/benchmark-martian.md`). Do not compare Ido's F1 with Cubic/Greptile/CodeRabbit numbers.
- **No precision figure for PROVEN findings** and no "share of checkable comments vs rivals": the
  APPROVAL.md P0-1 measurement on Martian's PRs is not done. Say "this finding is proven", not
  "our proven findings are 100% precise".
- **No money-guard recall on real reverted PRs** (the APPROVAL.md P0-3 target is not done). What
  exists: 100% recall on Ido's own 99-case set (12.5% of its 40 clean cases flagged, 2 of
  them by rules that post without the verifier), **71% on the 10-case held-out set**
  (`docs/moneyguard.md`). Quote the held-out number if asked.
- **No prodfix success rate**: the flow is tested on planted bugs, not measured on real incidents.
- **F1 0.79 / 0.88 are on Ido's own datasets**, not comparable with anyone's public number. Say so
  when quoting them.
- **Cost**: quote both, with the reason: $0.012 per review on the benchmark, $0.116 on 255 big
  real PRs (2 Dec run). The offline demo's `$0.000` is the canned model, not a price.
- **False alarms**: "10% of clean PRs flagged" is from real_v2 (407 PRs); PR (c) staying silent is
  one example, not a rate. Its `NONE` comes from a staged PR whose code change touches no money
  code (a README that mentions paise does not count since 9 Dec); renaming a real money helper
  would read `LOW` ("money code changed; no rule fired"), by design.
- **"PROVEN" is per finding, not per PR**: (b) has `0 proven`; its findings are rule and verifier
  findings. Do not say "every finding comes with a test".
- **The offline run's model answers are canned**: it shows what the machinery does with an answer,
  not that the live model finds the same bugs.
- Never say Ido "fixes production" directly: every fix goes through a PR, the repository's CI and
  the gates, with one-click revert.
