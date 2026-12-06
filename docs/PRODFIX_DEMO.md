# 90-second demo: production error → proven fix → auto-merge → redeploy

What the audience sees: a live shop crashes, and about a minute later the
fix is merged by Ido **with a test that proves it**, CI green, an audit
entry, and a one-click undo. No human touched the code.

Line to say: *"Others open a fix PR and wait for you. Ido merges only when it
can prove the fix: a test that fails before and passes after, your tests and
CI green, a small change, nothing risky. Otherwise it waits for you, and
tells you why."*

## Before the demo (once, 15 minutes)

1. Make a demo repository from `examples/prodfix-demo/` (its own repo, e.g.
   `<you>/ido-prodfix-demo`; **not** the ido-demo repo), push it, and install
   the Ido GitHub App on it. Its `.ido.yml` already opts in
   (`prodfix.auto_merge: true`), sets the test command and the required
   check `test`, and `.github/workflows/ci.yml` runs pytest.
2. Server settings (dev server, never the live Ido without the founder's yes):
   ```
   IDO_PRODFIX_ENABLED=true
   IDO_PRODFIX_SECRETS_KEY=<random 32+ chars>   # encrypts the per-repo secrets at rest
   IDO_PRODFIX_CI_POLL_SECONDS=15               # faster merge check for the stage
   ```
   Run `alembic upgrade head` (adds `production_incidents`,
   `prodfix_webhook_keys`, `prodfix_kill_switches`), restart API + worker.
   The worker image needs `pytest` installed, and the host must support the
   Landlock jail (Linux 6.12+; `python -c "from ido.prodfix.sandbox import
   sandbox_problem, SandboxConfig; print(sandbox_problem(SandboxConfig()) or 'ok')"`).
   Without it nothing runs: no proof, so the PR opens but never auto-merges.
   Then create the demo repository's own key (printed once):
   ```
   ido prodfix keys create <you>/ido-prodfix-demo --scheme ido
   # key pfk_xxxxxxxxxxxx (ido scheme) ... webhook URL path: /api/webhooks/errors/pfk_xxxxxxxxxxxx
   ```
3. "Deploy" the shop where the audience can see it (a laptop is fine):
   ```
   cd ido-prodfix-demo
   export IDO_ERRORS_URL=https://<ido-host>/api/webhooks/errors/pfk_xxxxxxxxxxxx
   export IDO_ERRORS_SECRET=<that key's secret>   # never shown on screen
   export GIT_SHA=$(git rev-parse HEAD)
   python app.py        # http://127.0.0.1:8080
   ```
   Redeploy = `git pull && GIT_SHA=$(git rev-parse HEAD) python app.py`
   (or any deploy-on-merge you already have).
4. Dry run once, then reset: close the fix PR, delete the `ido/fix/prod-*`
   and `ido/fix/revert-*` branches, `git revert` the merge on the demo repo,
   and delete the incident row (or change the planted function's name so the
   fingerprint is new).
5. Open three tabs: the shop, the demo repo's Pull requests page, and the
   Ido audit log (`GET /api/admin/audit` or the dashboard).

## On stage (90 seconds)

| Time | Do | Say |
|---|---|---|
| 0:00 | Tab 1: open `/report?day=2026-12-10` → `{"aov": 899.0}` | "A tiny shop, deployed, working." |
| 0:08 | Open `/report?day=2026-12-25` → **500** | "Christmas: no orders, and production crashes. Division by zero. The app reports it to Ido, like it would to Sentry." |
| 0:18 | Tab 2: refresh Pull requests. **"Ido prod fix: ZeroDivisionError in shop/pricing.py"** appears (about 20-40 s) | "Ido mapped the stack to the file, found the commit that introduced the line, wrote a two-line fix, and a test." |
| 0:35 | Open the PR. Scroll: Proof, Confidence table, Gates | "Here's the difference. The test failed on the old code with the same ZeroDivisionError, and passes with the fix. The repo's tests pass. A second model agrees. 4 lines, only the file in the stack, nothing risky. Confidence above 0.95. Every gate green, so Ido waits for CI." |
| 0:55 | Checks turn green; the PR shows **Merged by Ido**; the evidence comment appears | "CI is green. Ido merged it, pinned to the exact commit it proved." |
| 1:05 | Click **open the revert PR** in the comment (show the form, don't submit) | "And if you disagree, undo is one click." |
| 1:12 | Tab 3: the `prodfix_auto_merged` audit event | "Every auto-merge is in the append-only audit log with all the evidence." |
| 1:18 | Redeploy (`git pull`, restart), reload `/report?day=2026-12-25` → `{"aov": 0.0}` | "Redeployed. Fixed. Nobody touched the code." |
| 1:25 | | "It's off by default, opt-in per repo, there's a live kill switch, and payments, auth, migrations, config, scripts and CI files are never auto-merged." |

## If something goes wrong live

- **No PR after 60 s**: the webhook answer tells you why. Replay it by hand:
  ```
  BODY='{"error_type":"ZeroDivisionError","message":"division by zero","release":"'$GIT_SHA'","platform":"python","frames":[{"file":"shop/pricing.py","line":6,"function":"average_order_value"}]}'
  TS=$(date +%s)
  SIG=$(printf %s "$TS.$BODY" | openssl dgst -sha256 -hmac "$IDO_ERRORS_SECRET" | sed 's/^.* //')
  curl -s -X POST "$IDO_ERRORS_URL" -H "Content-Type: application/json" \
       -H "X-Ido-Timestamp: $TS" -H "X-Ido-Signature: sha256=$SIG" --data-binary "$BODY"
  ```
  `{"status":"duplicate"}` means this error was already seen: reset (step 4).
- **PR opened but "Auto-merge is blocked"**: that is the safety story, use
  it: read the blocking gate out loud ("CI is red", "the sandbox jail is
  unavailable", ...). Then fall back to the recorded video.
- **CI slow**: keep talking over the Proof section; the merge check retries
  every 15 s for 30 minutes.

## Show a refusal too (optional, 20 s)

In a copy of the demo repo where the same function lives in `shop/billing.py`,
trigger the same error. The PR opens with full proof and confidence, but
`BLOCKS: no_risky_paths (touches shop/billing.py)`: Ido never auto-merges
payment code.
