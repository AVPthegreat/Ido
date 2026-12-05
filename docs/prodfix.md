# Production error → fix PR → guarded auto-merge (`prodfix`)

Ido takes an error from production, finds the code and the change behind it,
writes a minimal fix **and a regression test that reproduces the error**,
proves both in a sandbox, and opens a fix PR. It merges that PR by itself
only when a set of measured gates all hold. Every merge is audited, explained
on the PR and comes with a ready one-click revert.

Rivals (Cursor Rollouts, Sentry Seer Autofix, Datadog Bits Code) open fix or
revert PRs; none of them merges. The difference here is the gate: a fix is
merged only when it is *proven* (test fails before, passes after), the
repository's own tests and CI are green, it is small, it stays inside the
stack trace, and it touches nothing risky.

**Everything is off by default.** Code: `src/ido/prodfix/`, endpoint
`src/ido/api/routers/prodfix.py`, table `production_incidents`
(migration `prodfix_0001`).

## Flow

```
error webhook ─▶ intake ─▶ diagnose ─▶ fix ─▶ prove ─▶ verify ─▶ score ─▶ PR (always)
 (signed)      (dedupe)  (frames,     (1 model  (sandbox) (2nd     (formula)   │
                          suspect      call)              model)               ▼
                          commit)                                   gates all green?
                                                               no ─▶ human decides (reasons on PR)
                                                               yes ─▶ wait for CI ─▶ merge (pinned sha)
                                                                       ─▶ audit + evidence comment
                                                                       ─▶ revert branch + 1-click link
```

## 1. Intake: `POST /api/webhooks/errors`

Checks, in order (cheapest first):

| Check | Answer |
|---|---|
| `IDO_PRODFIX_ENABLED` false, or no `IDO_PRODFIX_WEBHOOK_SECRET` | 404 |
| more than `IDO_PRODFIX_RATE_LIMIT_PER_MINUTE` (60) requests per IP | 429 + `Retry-After` |
| body over `IDO_PRODFIX_MAX_BODY_BYTES` (256 KB; declared or streamed) | 413 |
| HMAC-SHA256 of the raw body does not match | 401 |
| not JSON, no `owner/name` repository, no app frame with file + line | 400 |
| same fingerprint already known | 200 `duplicate` (occurrences +1, no new job) |
| over `IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY` (5) new errors today | 200 `rate_limited` (kept, not worked on) |
| new error | 202 `accepted`, fix job enqueued |

Signatures: `X-Ido-Signature: sha256=<hex>` or Sentry's
`Sentry-Hook-Signature: <hex>`, both HMAC-SHA256 with the shared secret,
compared in constant time. The secret is read from settings and never logged.

**Fingerprint** = sha256(repository, error type, top 3 app frames as
`path:function`). Line numbers and the message are left out: lines move
between releases and messages carry values that differ every time.

Accepted bodies:

- **Generic** (any app, see `examples/prodfix-demo/error_reporter.py`):
  ```json
  {"repository": "acme/shop", "error_type": "ZeroDivisionError",
   "message": "division by zero", "release": "<deployed commit sha>",
   "environment": "production",
   "frames": [{"file": "/srv/app/shop/pricing.py", "line": 6, "function": "average_order_value"}]}
  ```
  `frames` are crash-site first; instead of `frames` you can send a raw
  Python traceback or JavaScript stack in `stacktrace`.
- **Sentry** event / issue-alert webhooks (`data.event`, `data.error` or a
  top-level `event`). Sentry does not know the GitHub repository: put it in
  the URL, `.../api/webhooks/errors?repo=acme/shop`. The release is read from
  `event.release` (or the `sentry:release` tag); a commit sha inside it
  (`shop@3f2a1bc`) is the deployed commit.

## 2. Diagnose

- The repository must be installed in Ido and active. The fix base is the
  head of its default branch; the deployed commit is the error's release sha
  (or the base when unknown).
- **Frames → files**: each app frame's path is tried as repo-relative
  suffixes, longest first (`srv/app/shop/pricing.py`, `app/shop/...`,
  `shop/pricing.py`), at most 6 reads per frame and 6 frames. Library frames
  (site-packages, node_modules) are never mapped.
- **Suspect commit**: GraphQL blame of the crash line at the deployed sha;
  fallback: the last commit touching the crash file. Plus the merged PR that
  contains it. Shown on the fix PR; not used in the merge decision.
- One model call (role `fix`, prompt `prodfix.md`): root cause, ONE minimal
  unified diff for ONE file, and a NEW regression test file. Inputs are
  wrapped as untrusted data (an error message often carries user input).
- The patch goes through the existing fix validation chain
  (`ido.fixes.worker.validate_patch`: size cap, single file, anchored hunks,
  real `git apply`, syntax check) against the fix base, and is applied with
  `ido.fixes.service.apply_preview`, so the pushed bytes are the validated
  bytes. The test path must be a new, plain relative test file (never an
  existing file, never `conftest.py` or another risky path, at most 300 lines).

## 3. Prove (sandbox)

On the repository at the fix base (GitHub tarball, safely extracted):

1. add the test, run it on the unfixed code: it must **fail**, and its output
   must contain the production error type (it reproduces *that* error);
2. apply the fix, run it again: it must **pass**;
3. run the repo's own tests (`.ido.yml` `prodfix.test_command`) on the fixed code.

Runner: `python -m pytest -q <test>` for `.py`, `node --test <test>` for JS.
Sandbox (`src/ido/prodfix/sandbox.py`): empty environment (no `IDO_*`, no
tokens), HOME in the temp dir, CPU / memory / file-size rlimits, wall-clock
timeout that kills the process group, no stdin. Network: a kernel network +
PID namespace (`unshare -rn --pid --mount-proc`) when the host allows
unprivileged user namespaces. If it does not, the default
(`IDO_PRODFIX_SANDBOX_REQUIRE_NETNS=true`) **refuses to run**: no proof, so
no auto-merge, but the PR still opens for a human. On a demo host you can set
it to `false`: tests then run with "process" isolation (a Python socket guard
that blocks inet connections, the worker made non-dumpable so its
`/proc/<pid>/environ` is unreadable). That fallback is best effort: native
code can bypass the socket guard, and files the worker user can read stay
readable. The isolation used is printed on the PR.

When the proof job's container sandbox (demo-day P0-1) lands on main, swap it
in `sandbox.run_sandboxed`; nothing else changes.

## 4. Confidence

A weighted sum of measured signals (`src/ido/prodfix/confidence.py`). The
model's own rating is 5%.

| Signal | Weight | Value |
|---|---|---|
| `regression_proven` | 0.40 | 1 if the test failed before (with the production error type in its output) and passed after |
| `existing_tests` | 0.15 | 1 if the repo's test command passed after the fix; 0 if it failed or is not configured |
| `verifier_agrees` | 0.15 | 1 if an independent verifier call (role `verifier`, prompt `prodfix-verify.md`) agrees the fix removes the root cause |
| `small_fix` | 0.10 | 1 at ≤ 10 changed lines, linear down to 0 at 60 |
| `frames_only` | 0.10 | 1 if the fix touches only a file in the stack trace |
| `no_risky_paths` | 0.05 | 1 if no touched path is risky |
| `model_self_rating` | 0.05 | the fix model's confidence (0..1) |

`confidence = Σ weight × value`, rounded to 4 places.

What this means at the default threshold 0.90:
- no proven regression test → at most **0.60**;
- no repo tests configured, or verifier disagrees → at most **0.85**;
- so an auto-merge needs proof **and** repo tests **and** the verifier, and
  then most of small / in-stack / not risky.

**Calibration, honestly:** these weights are priors chosen so that no single
soft signal can carry a merge; they are not yet fitted to outcomes. Every PR
and every merge stores the full signal vector in the audit log
(`prodfix_pr_opened`, `prodfix_auto_merged`), so the weights can be fitted
against which merged fixes humans later revert. Until there is that data,
the hard gates below, not the score, are what make auto-merge safe.

## 5. Merge policy

The fix PR is **always** opened (branch `ido/fix/prod-<incident>` from the
default branch head, into the default branch; Ido never writes to an
existing branch: `push_files_branch` only creates a new ref under
`IDO_FIX_BRANCH_PREFIX` and refuses anything else).

Auto-merge happens only when **all** of these hold:

| Gate | Rule |
|---|---|
| `kill_switch_off` | `IDO_PRODFIX_KILL_SWITCH` is false. Read **live** at merge time: flipping it stops merges already waiting for CI |
| `repo_opted_in` | `.ido.yml` on the default branch has `prodfix: {auto_merge: true}` (default false; re-read at merge time, so opting out stops pending merges; a fix branch can not opt itself in) |
| `confidence` | ≥ `IDO_PRODFIX_AUTO_MERGE_THRESHOLD` (default 0.90) |
| `no_risky_paths` | no touched path matches the risky globs: migrations (`*migrations/*`, `alembic/*`, `*.sql`), auth (`*auth*`, `*login*`, `*session*`, `*permission*`, `*password*`, `*token*`, ...), payments (`*payment*`, `*billing*`, `*checkout*`, `*invoice*`, `*stripe*`, `*razorpay*`, ...), config/deploy (`*.yml`, `*.toml`, `*.json`, `*.env*`, `*config*`, `*settings*.py`, `.github/*`, `Dockerfile`, requirements, lockfiles, `conftest.py`), plus the repo's `prodfix.risky_paths`. Deliberately broad: a false block costs one human click |
| `diff_small` | fix changed lines ≤ `IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES` (default 30; the added test is not counted) |
| `base_matches_deploy` | the fixed file is identical at the deployed commit and at the fix base (otherwise the proof ran on other code) |
| `ci_green` | the required checks on the PR head all passed: `prodfix.required_checks` from `.ido.yml`, else branch protection's required checks, else every reported check. No checks at all is never green |
| `pr_untouched` | the PR is still open and its head is still Ido's proven commit; the merge call pins `sha`, so GitHub refuses if anyone pushed meanwhile |

The merge check runs on the worker's scheduler every
`IDO_PRODFIX_CI_POLL_SECONDS` (60) for up to `IDO_PRODFIX_CI_WAIT_MINUTES`
(30). If any gate fails, the incident becomes `needs_human` and Ido comments
the reason and every gate's state on the PR. On merge (squash):

- audit event `prodfix_auto_merged` with signals, gates, CI, head and merge sha;
- a PR comment with the evidence;
- a revert branch `ido/fix/revert-<incident>` (fix file restored, test
  removed) and a one-click **open the revert PR** link. Ido never merges the
  revert by itself.

## Settings (server)

| Setting | Default | Meaning |
|---|---|---|
| `IDO_PRODFIX_ENABLED` | false | the endpoint exists |
| `IDO_PRODFIX_WEBHOOK_SECRET` | "" | HMAC secret (required) |
| `IDO_PRODFIX_KILL_SWITCH` | false | true = never auto-merge |
| `IDO_PRODFIX_AUTO_MERGE_THRESHOLD` | 0.90 | confidence needed |
| `IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES` | 30 | max changed lines of the fix |
| `IDO_PRODFIX_MAX_BODY_BYTES` | 262144 | webhook body cap |
| `IDO_PRODFIX_RATE_LIMIT_PER_MINUTE` | 60 | per client IP |
| `IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY` | 5 | new errors per repo per UTC day that start a fix job |
| `IDO_PRODFIX_CI_WAIT_MINUTES` / `_CI_POLL_SECONDS` | 30 / 60 | merge check |
| `IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS` | 120 | per test run |
| `IDO_PRODFIX_SANDBOX_MEMORY_MB` | 1024 | address-space limit |
| `IDO_PRODFIX_SANDBOX_REQUIRE_NETNS` | true | refuse to run tests without a network namespace |
| `IDO_PRODFIX_TARBALL_MAX_BYTES` | 50 MB | repository download cap |

Model calls go through the normal budget guard (`IDO_MAX_USD_*`) and the
team plan check, with roles `fix` and `verifier`.

## Per repository (`.ido.yml`)

```yaml
prodfix:
  auto_merge: true                                     # opt in (default false)
  test_command: "python -m pytest -q -p no:cacheprovider tests"
  required_checks: ["test"]                            # CI checks that must pass
  risky_paths: ["src/ledger/*"]                        # adds to the built-in list
```

## Statuses (`production_incidents.status`)

`received` → `diagnosing` → `pr_open` (waiting for CI) → `merged`, or
`needs_human` (PR open, a gate failed; reason in `decision`), or `failed` (no
PR: no frame mapped, no safe fix, validation failed). `rate_limited`: over the
daily cap.

## Security notes

- The webhook is authenticated (HMAC), size-capped, rate-limited and
  deduplicated before any work starts; the secret never appears in logs,
  responses or the audit log.
- Model inputs (error message, frames, file contents) are wrapped as
  untrusted data, and the message is cut to 500 characters, because an error
  message often contains end-user input (a prompt-injection channel).
- The generated test runs (a) in Ido's sandbox and (b) in the repository's
  own CI on the `ido/fix/prod-*` branch, before any human has looked at it.
  For (b), keep deploy and other sensitive CI secrets in GitHub environments
  restricted to protected branches, so a fix branch's CI run never receives
  them. This is the same exposure as any bot-opened branch; the verifier and
  the size caps reduce it, they do not remove it.
- Ido only ever creates new refs under the fix prefix, and merges only with
  the head sha pinned to the commit it proved.

## Limits (not done yet)

- Python and JavaScript regression tests only; the test runs with the
  worker's interpreter (the worker image needs `pytest`; `node` for JS), not
  the repo's own dependency set. A repo whose tests need extra packages gets
  `existing_tests: failed`, which keeps it below the threshold (safe, but no
  auto-merge).
- One file per fix. No GitLab/Bitbucket.
- The score weights are priors; see "Calibration" above.
- No dashboard page yet; incidents are in the table and the audit log.

Demo: `docs/PRODFIX_DEMO.md`. Tests: `tests/unit/test_prodfix.py`,
`tests/integration/test_prodfix_flow.py`.
