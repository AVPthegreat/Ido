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
`src/ido/api/routers/prodfix.py`, tables `production_incidents`,
`prodfix_webhook_keys`, `prodfix_kill_switches` (migrations `prodfix_0001`,
`prodfix_0002`).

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

## 1. Intake: `POST /api/webhooks/errors/<key id>`

**One key per repository.** `ido prodfix keys create owner/name` (the
repository must be installed in Ido and active) prints a key id
(`pfk_` + 12 characters, goes in the URL) and a secret (shown once). The
key row binds the secret to that repository and its installation. The
intake takes the repository **from the key**: a body (or `?repo=`) cannot
choose it, and a body that names another repository is refused with 400.
So a leaked secret can at most file errors against its own repository.

Secrets at rest: HMAC needs the raw secret on both sides, so it cannot be a
one-way hash like Ido's API keys. It is encrypted with Fernet under a key
derived from `IDO_PRODFIX_SECRETS_KEY` (server environment only); a database
dump alone reveals no secret. No master key = the endpoint does not exist.

Keys: `ido prodfix keys create|rotate|revoke|list` (CLI), or
`POST /api/admin/prodfix/keys/rotate {"repository": ..., "grace_minutes": 0}`
(admin bearer token; the new secret is in that answer only). Rotation
expires the old key now, or after a grace period of up to a day so the
sender can switch without losing errors. `--import-secret-stdin` stores a
secret the sender chose (a Sentry integration's client secret).
Every key change is audited (`prodfix_key_created|rotated|revoked`).

Checks, in order:

| Check | Answer |
|---|---|
| `IDO_PRODFIX_ENABLED` false, or no usable `IDO_PRODFIX_SECRETS_KEY` (32+ chars) | 404 |
| only when `IDO_PRODFIX_TRUSTED_IP_HEADER` is set: more than `IDO_PRODFIX_IP_RATE_LIMIT_PER_MINUTE` (120) requests from the real client IP in that header | 429 |
| body over `IDO_PRODFIX_MAX_BODY_BYTES` (256 KB; declared or streamed) | 413 |
| unknown / expired key, missing or stale timestamp, bad HMAC | 401 (all look the same) |
| more than `IDO_PRODFIX_RATE_LIMIT_PER_MINUTE` (60) signed requests for this key, or `IDO_PRODFIX_RATE_LIMIT_PER_INSTALLATION_MINUTE` (120) for all keys of the installation | 429 + `Retry-After` |
| the same signature, or the same delivery id (`Request-ID` from Sentry, optional `X-Ido-Delivery`), again within 10 minutes (replay) | 409 |
| the shared replay cache (Redis) unreachable | 503 (never accepted unchecked) |
| not JSON, no app frame with file + line, body names another repository | 400 |
| same fingerprint already known | 200 `duplicate` (occurrences +1, no new job) |
| over `IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY` (5) new errors today | 200 `rate_limited` (kept, not worked on) |
| new error | 202 `accepted`, fix job enqueued |

Rate limits count only requests whose signature checked out. The socket
peer behind a reverse proxy is the proxy, so a per-IP limit on it would let
any unauthenticated sender lock out every real one; the optional pre-auth
limit therefore uses only the proxy's header for the real client address.

Signatures (HMAC-SHA256 with the key's secret over the **raw** body bytes,
compared in constant time):

- generic senders: `X-Ido-Timestamp: <unix seconds>` and
  `X-Ido-Signature: sha256=<hex HMAC(secret, "<timestamp>." + body)>`. The
  timestamp is inside the MAC and must be within
  `IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS` (300) of the server clock.
- Sentry: `Sentry-Hook-Timestamp` (must be within the window) and
  `Sentry-Hook-Signature: <hex HMAC(secret, body)>`. Sentry does not sign
  its timestamp, so for Sentry the window is weaker.

For both, an accepted signature **and** the delivery id are remembered in
Redis (`SET NX`, TTL `IDO_PRODFIX_REPLAY_TTL_SECONDS`, 600, but never less
than twice `IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS`: a timestamp is accepted
while it is within the window on either side of the server clock, so the
cache entry must outlive that whole span), shared by every API worker, so one delivery is accepted once whichever replica it hits.
Keys are hashed. Because Sentry's timestamp is not signed, a captured Sentry
delivery can be re-dated: inside 10 minutes the cache refuses it; after
that it can at most bump the existing incident's counter (fingerprint
dedupe), never start a second fix job. A 503 or 429 answer does not consume
the claims, so the sender's retry goes through; when Redis fails part-way
through one delivery's claims, the claims already made are released before
the 503.

**Fingerprint** = sha256(repository, error type, top 3 app frames as
`path:function`). Line numbers and the message are left out: lines move
between releases and messages carry values that differ every time.

Accepted bodies:

- **Generic** (any app, see `examples/prodfix-demo/error_reporter.py`):
  ```json
  {"error_type": "ZeroDivisionError",
   "message": "division by zero", "release": "<deployed commit sha>",
   "environment": "production",
   "frames": [{"file": "/srv/app/shop/pricing.py", "line": 6, "function": "average_order_value"}]}
  ```
  `frames` are crash-site first; instead of `frames` you can send a raw
  Python traceback or JavaScript stack in `stacktrace`. A `repository`
  field is optional and must match the key's repository. Add
  `"platform": "python"` (or `node`, `go`, `java`, `ruby`, `php`, ...):
  without a server-side platform the fix is a PR only (see "Origin").
- **Sentry** event / issue-alert webhooks (`data.event`, `data.error` or a
  top-level `event`). The repository is the key's (the key id is in the
  webhook URL you give Sentry). The release is read from
  `event.release` (or the `sentry:release` tag); a commit sha inside it
  (`shop@3f2a1bc`) is the deployed commit. `event.platform`,
  `event.sdk.name` and `event.project` are recorded with the incident.
  **A Sentry delivery never auto-merges** (see "Origin").

### Origin: what Ido trusts in a payload

The frames, release and message come from the payload. A Sentry **browser
or mobile DSN is public** (it ships in the page or the app): anyone can
send an event with any frames, release, message, **`platform` and
`sdk.name`** through it, and Sentry forwards it to Ido signed with the real
integration secret. Nothing in a Sentry event proves it came from a
server. So the signature alone does not make the content trustworthy.

**Errors that arrive through the Sentry integration never auto-merge**:
they open a fix PR only (decision, 6 Dec 2026). Auto-merge is possible only
for the **generic webhook signed with the per-repository key** in the Ido
scheme (`X-Ido-Signature`), i.e. the customer's own server. Ido records the
origin of every error (`evidence.origin`: `source`, `scheme`, `key_id`,
`platform`, `sdk`, `server_side`, `sentry_project`) and auto-merges only
when (`trusted_origin` gate):

- the delivery came through this endpoint and its signature checked out
  with the repository's own key (`authenticated`, set only by the endpoint);
- the body is the generic shape **and** it was signed in the Ido scheme (a
  Sentry-shaped body, or any body signed with `Sentry-Hook-Signature`, is
  PR only);
- the event names a **server-side platform**: `platform` in python, node, go,
  ruby, php, elixir, java, csharp, rust, perl; and the SDK name is not a
  browser / mobile / desktop one (`sentry.javascript.browser`, `react`,
  `vue`, `angular`, `nextjs`, `android`, `cocoa`, `react-native`,
  `flutter`, `electron`, ...). JavaScript-family SDKs count only as
  `sentry.javascript.node|bun|deno|*serverless|nestjs`. No platform =
  untrusted.

**Optional, off by default: server-only Sentry projects.**
`IDO_PRODFIX_SENTRY_SERVER_PROJECTS` lists `<key id>:<sentry project id>`
pairs (comma-separated, e.g. `pfk_abc123def456:4501234`). Add a pair only
after checking that the Sentry project has no browser / mobile DSN (no
client SDK sends to it), because the project id is the one thing in the
event that Sentry, not the sender, sets (from the DSN used). A Sentry event
from a listed project, through that key, whose platform / SDK also classify
as server-side passes `trusted_origin`. The list is re-read at merge time:
removing a pair stops merges already waiting for CI. Empty = no Sentry
error ever auto-merges.

Everything else still gets a fix **PR**, never an auto-merge. On top of
that, for every error:

- the **release** must be a commit that exists and is an ancestor of (or
  equal to) the default branch head (GitHub compare release...head:
  `ahead`/`identical`, merge base = release). A release Ido cannot find on
  the default branch is refused outright (no PR, nothing read at that sha);
  no release at all = the base is used and the fix is a PR only
  (`release_verified`);
- every application frame Ido examines must be a **file:line that exists**
  at that release; one that does not = PR only (`frames_verified`);
- the release must be **recent**: at most `IDO_PRODFIX_RELEASE_MAX_BEHIND`
  (50) commits behind the default branch head (GitHub compare `ahead_by`;
  unknown = not recent), and **every mapped frame file must be identical at
  the release and at the head**. An old ancestor release can describe code
  that has since changed; such fixes are PR only (`release_fresh`).

## 2. Diagnose

- The repository must be installed in Ido and active. The fix base is the
  head of its default branch; the deployed commit is the error's release sha,
  verified to be on the default branch (see "Origin"; the base when the
  error names no release).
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
  existing file, never a risky path, at most 300 lines), named
  `test_*.py` / `*_test.py` or `*.test.js|mjs|cjs|ts`, under a `tests/`,
  `test/` or `__tests__/` directory.
- **No shadowing names** (`ido.prodfix.testpaths`). Python puts the test's
  directory and the repository root on `sys.path` ahead of site-packages,
  so `tests/pytest.py` would replace pytest itself: it could fake "fails
  before, passes after" and, once merged, make every CI `python -m pytest`
  exit 0. Refused for the test (no PR) and never auto-merged for the fix
  file: any file whose module name is a standard-library module or a
  top-level package installed in Ido's environment, plus `pytest`, `test`,
  `conftest`, `sitecustomize`, `usercustomize`, `setup`, `manage`,
  `settings`, `__init__`, `__main__` and any `*.pth`. (The fix file
  already exists at the base, so it cannot introduce a new shadow; a human
  still decides on it.)
- **Every model-chosen path** (the fix target and the test file) must be a
  plain relative path (no leading `/`, no `..`, no empty or `.` parts, not
  under `.git`, ordinary characters only) before Ido reads, patches or
  writes it, and on disk it is joined with `safe_join`: it must resolve
  inside the repository copy with no symlink on the way
  (`src/ido/fixes/paths.py`). The same check guards the existing `/ido fix`
  validation (`validate_patch`).

## 3. Prove (sandbox)

On the repository at the fix base (GitHub tarball, safely extracted:
regular files and directories only, no links, no absolute or `..` paths,
nothing under `.git`, size and file-count caps):

1. add the test, run it on the unfixed code: it must **fail**, and its output
   must contain the production error type (it reproduces *that* error);
2. apply the fix, run it again: it must **pass**;
3. run the repo's own tests (`.ido.yml` `prodfix.test_command`) on the fixed code.

**Each of the three runs gets its own freshly extracted copy** of the
repository, made read-only, and its own empty scratch directory. Nothing a
run writes is visible to the next, so a test cannot leave a marker on its
first run and pass on the second to fake "fails before, passes after".

Runner: `python -m pytest -q <test>` for `.py`, `node --test <test>` for JS.

**Vetting** (`ido.prodfix.testvet`, before the first run). The regression
test goes through dd-proof's allowlist (`ido.proof.vet.vet_test_code`:
allowlisted imports, names and attributes only; no `open`, `eval`,
`getattr`, dunders such as `__file__`, process / file / environment
access), and it must test **behaviour, not source**: refused are string
literals naming the fixed file (outside a JS import), `getsource*`,
`linecache`, `tokenize`, `importlib`, `.read*`, `co_filename`, ... in
Python, and `toString`, `String(...)`, `.join`, `${...}`, `+` with a
string and loose `==` in JavaScript (each turns a function into its source
text). JS `../` imports are allowed when they stay inside the repository.
A test that fails vetting still runs (the PR shows its output) but the
`test_vetted` gate blocks the auto-merge.

**The jail.** Every prodfix execution goes through the same locked jail as
proof-carrying findings (`ido.proof.sandbox.run_jail`, `ido/proof/_jail.py`);
there is no second sandbox. It needs no user or network namespaces (many
hosts forbid them):

- **Landlock** (ABI ≥ `IDO_PROOF_MIN_LANDLOCK_ABI`, default 6 = Linux 6.12+):
  the repository copy, the interpreter and system libraries are read-only;
  the run's scratch directory (HOME and TMPDIR) is the only writable place.
  `/proc` is limited to the jail's own `/proc/self`: the worker's
  `/proc/<pid>/environ` (API keys, tokens) and every other process's `/proc`
  cannot be opened; neither can `.env` files or keys anywhere on the host.
- **seccomp**: `socket(2)` fails for every address family, so there is no
  network for Python, node, native code, `subprocess` children or `ctypes`
  alike; `ptrace`, `process_vm_*`, `setsid`, `setpgid`, `kill(-1)` /
  `kill(-pgid)`, new user namespaces and file-metadata changes fail too.
- **rlimits**: CPU seconds, address space, file size, open files, no core
  dumps, and `RLIMIT_NPROC` = what the uid already runs + a small margin
  (`IDO_PROOF_MAX_PROCESSES`, 16): a fork bomb stops there. Optional cgroup
  v2 leaf with `memory.max` / `pids.max` (`IDO_PROOF_CGROUP_PARENT`), and an
  optional separate uid (`IDO_PROOF_JAIL_UID`) when the worker runs as root.
- **environment**: only PATH, HOME/TMPDIR (scratch), LANG, PYTHONPATH (the
  repository), PYTHONDONTWRITEBYTECODE, CI. No `IDO_*`, no token, no key.
- **kill**: the run is its own session; `setsid`/`setpgid` are denied, so
  nothing can leave the process group, and at the deadline
  (`IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS`) the whole group is killed (and the
  cgroup, when configured). A CPU-rlimit kill counts as a timeout.
- **programs**: `python`/`pytest` = the worker's interpreter (or
  `IDO_PROOF_PYTHON`), `node` = `IDO_PROOF_NODE`; anything else in a
  `test_command` must resolve under `/usr` or `/bin`.

**Fail closed.** If the jail cannot be set up (not Linux, no Landlock, ABI
below the minimum, cgroup or uid setup failing), nothing runs: the proof
records why, the score stays at most 0.60, so no auto-merge, and the PR
still opens for a human. Landlock is always required for prodfix, whatever
`IDO_PROOF_REQUIRE_LANDLOCK` says. The layers actually applied are printed
on the PR ("isolation: rlimits,landlock-abi7,landlock-net,landlock-scope,seccomp").

## 4. Confidence

A weighted sum of measured signals (`src/ido/prodfix/confidence.py`). The
fix model's own rating is **recorded but weighted 0**: a model saying
"I'm sure" can never lift a fix over the threshold.

| Signal | Weight | Value |
|---|---|---|
| `regression_proven` | 0.40 | 1 if the test failed before (with the production error type in its output) and passed after, each on a fresh copy |
| `existing_tests` | 0.15 | 1 if the repo's test command passed after the fix; 0 if it failed or is not configured |
| `verifier_agrees` | 0.15 | 1 if an independent verifier call (role `verifier`, prompt `prodfix-verify.md`) agrees the fix removes the root cause |
| `small_fix` | 0.10 | 1 at ≤ 20 changed lines (fix **plus** regression test), linear down to 0 at 80 |
| `frames_only` | 0.10 | 1 if the fix touches only a file in the stack trace (also a hard gate) |
| `no_risky_paths` | 0.10 | 1 if no touched path is risky (also a hard gate) |
| `model_self_rating` | 0.00 | the fix model's confidence: shown in the PR table, not counted |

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

Auto-merge happens only when **all** of these hold. Each is a hard gate: no
score can make up for one that fails.

| Gate | Rule |
|---|---|
| `kill_switch_off` | the live kill switch (database, global or this repository) is off and `IDO_PRODFIX_KILL_SWITCH` is false; see "Kill switch" |
| `repo_opted_in` | `.ido.yml` on the default branch has `prodfix: {auto_merge: true}` (default false; re-read at merge time, so opting out stops pending merges; a fix branch can not opt itself in) |
| `trusted_origin` | the **generic** webhook, signed in the Ido scheme with the repository's key, naming a server-side platform (see "Origin"). Sentry deliveries are PR only (their platform / SDK are written by the sender), unless the Sentry project is on the off-by-default `IDO_PRODFIX_SENTRY_SERVER_PROJECTS` list |
| `release_verified` | the release is a commit on the default branch (ancestor of or equal to its head) |
| `frames_verified` | every examined application frame is a file:line at that release |
| `release_fresh` | the release is at most `IDO_PRODFIX_RELEASE_MAX_BEHIND` (50) commits behind the head, and every mapped frame file is identical at the release and at the head |
| `test_vetted` | the regression test passed the allowlist and does not read the fixed file's source |
| `confidence` | ≥ `IDO_PRODFIX_AUTO_MERGE_THRESHOLD` (default 0.90) |
| `fix_in_stack_frames` | the fixed file is one of the files the production stack trace mapped to |
| `source_files_only` | every touched path (fix **and** test) is application source: extension in `.py .js .mjs .cjs .ts .tsx .jsx .go .java .rb .php .rs`, and not a dotfile or under a dot-directory (`.github/`, `.husky/`, `.eslintrc.js`, ...), not under a tooling directory (`scripts/`, `bin/`, `ci/`, `hooks/`, `build/`, `deploy/`, `infra/`, `docker/`, `tools/`, `vendor/`, `node_modules/`, `third_party/`), not a build / packaging / test-runner file (`setup.py`, `conftest.py`, `noxfile.py`, `manage.py`, `sitecustomize.py`, `build.rs`, `gulpfile.js`, `*.config.*`, `*.conf.*`, `*rc.js`, ...). Shell scripts, Makefiles, Dockerfiles, YAML/JSON/TOML, lockfiles and package manifests are never auto-merged (`policy.auto_merge_path_problem`) |
| `fix_not_in_tests` | the **fixed** file is not under `tests/`, `test/`, `spec/`, `specs/`, `__tests__/`, `__mocks__/`, `fixtures/`, `testdata/`, `e2e/` (and similar) and is not named like a test (`test_*.py`, `*_test.py`, `*.test.js`, `*.spec.ts`, ...): a "fix" there changes what CI checks, not the code that crashed |
| `no_sensitive_constructs` | the fix patch changes **no import line, no decorator and no module-level `UPPER_CASE` assignment**. Checked on the patch's changed lines (any language: `import`, `from x import`, `require(`, `export ... from`, `use`, lines starting with `@`, unindented `NAME = ...` / `const NAME =`), and for Python also by comparing the syntax trees before and after (catches a changed line inside a multi-line import, constant or decorator). Each can change behaviour far from the crash site |
| `no_risky_paths` | no touched path matches the risky globs: migrations (`*migrations/*`, `alembic/*`, `*.sql`), auth (`*auth*`, `*login*`, `*session*`, `*permission*`, `*password*`, `*token*`, ...), payments (`*payment*`, `*billing*`, `*checkout*`, `*invoice*`, `*stripe*`, `*razorpay*`, ...), config/deploy (`*.yml`, `*.toml`, `*.json`, `*.env*`, `*config*`, `*settings*.py`, `settings/*`, `.github/*`, `Dockerfile`, requirements, lockfiles, `conftest.py`), configuration modules in any directory and with any extension (`conf.*`, `urls.*`, `routes.*`, `constants.*`, `const.*`, `wsgi.*`, `asgi.*`, `middleware.*`, `*middleware*`, `*cors*`, `env.*`, `environment.*`, `flags.*`, `*feature_flag*`, `features.*`), plus the repo's `prodfix.risky_paths`. Deliberately broad: a false block costs one human click |
| `diff_small` | fix changed lines **plus the regression test's lines** ≤ `IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES` (default 60) |
| `base_matches_deploy` | the fixed file is identical at the deployed commit and at the fix base (otherwise the proof ran on other code) |
| `required_checks` | the repository names its required CI checks: `.ido.yml` `prodfix.required_checks` and/or branch protection's required checks (both count, all must pass). None named = never auto-merged |
| `ci_green` | every required check on the PR head concluded `success`. `skipped`, `neutral`, `cancelled` and anything else is **not** a pass; a required check not reported yet is pending. A check run counts only when it comes from an expected GitHub App (`IDO_PRODFIX_REQUIRED_CHECK_APPS` or `.ido.yml` `prodfix.required_check_apps`: app slugs or numeric app ids, default `github-actions`); a commit status only when its creator login is listed. Same-name checks from any other app are ignored (any app with `checks:write` could post a green "ci") |
| `pr_untouched` | the PR is still open and its head is still Ido's proven commit |

The merge check runs on the worker's scheduler every
`IDO_PRODFIX_CI_POLL_SECONDS` (60) for up to `IDO_PRODFIX_CI_WAIT_MINUTES`
(30). When everything is green it reads the kill switch, the static gates,
the PR head and the required checks **once more, immediately before the
merge call**, and the merge call pins `sha` to Ido's proven commit, so
GitHub itself refuses if anyone pushed in between. If any gate fails, the
incident becomes `needs_human` and Ido comments the reason and every gate's
state on the PR. On merge (squash):

- audit event `prodfix_auto_merged` with signals, gates, required checks,
  CI, head and merge sha;
- a PR comment with the evidence;
- a revert branch `ido/fix/revert-<incident>` and a one-click **open the
  revert PR** link. The revert **reverse-applies the merged patch** to the
  file as it is in the merge commit (`git apply -R`), so edits others made
  to that file since Ido's fix base are kept; the regression test is
  removed only if it is still exactly Ido's. If the patch no longer
  reverses cleanly, no branch is pushed and the comment says to revert the
  merge commit by hand. Ido never merges the revert by itself.

## Kill switch

Live, in the database (`prodfix_kill_switches`), read on **every** merge
decision: when the PR is opened, at every merge check, and right before the
merge call. No restart, no settings cache:

```
ido prodfix kill-switch on --reason "incident 42"      # every repository
ido prodfix kill-switch on --repo acme/shop             # one repository
ido prodfix kill-switch off [--repo acme/shop]
ido prodfix kill-switch status
curl -X POST -H "Authorization: Bearer $IDO_ADMIN_TOKEN" \
     -d '{"engaged": true, "reason": "incident 42"}' https://<ido>/api/admin/prodfix/kill-switch
```

If the switch cannot be read (database error), it counts as engaged. The env
var `IDO_PRODFIX_KILL_SWITCH=true` is an additional hard off (it needs a
restart, and the database cannot turn it back on). Every change is audited
(`prodfix_kill_switch_on|off`).

## Settings (server)

| Setting | Default | Meaning |
|---|---|---|
| `IDO_PRODFIX_ENABLED` | false | the endpoint exists |
| `IDO_PRODFIX_SECRETS_KEY` | "" | master key (32+ chars) that encrypts the per-repo secrets; required |
| `IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS` | 300 | replay window for the signed timestamp |
| `IDO_PRODFIX_KILL_SWITCH` | false | hard off (the live switch is in the database) |
| `IDO_PRODFIX_AUTO_MERGE_THRESHOLD` | 0.90 | confidence needed |
| `IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES` | 60 | max changed lines of the fix plus the test |
| `IDO_PRODFIX_MAX_BODY_BYTES` | 262144 | webhook body cap |
| `IDO_PRODFIX_RATE_LIMIT_PER_MINUTE` | 60 | signed requests per key |
| `IDO_PRODFIX_RATE_LIMIT_PER_INSTALLATION_MINUTE` | 120 | signed requests for all keys of one installation |
| `IDO_PRODFIX_TRUSTED_IP_HEADER` | "" | e.g. `x-real-ip`; enables the pre-auth per-IP limit |
| `IDO_PRODFIX_IP_RATE_LIMIT_PER_MINUTE` | 120 | that pre-auth limit |
| `IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY` | 5 | new errors per repo per UTC day that start a fix job |
| `IDO_PRODFIX_CI_WAIT_MINUTES` / `_CI_POLL_SECONDS` | 30 / 60 | merge check |
| `IDO_PRODFIX_REQUIRED_CHECK_APPS` | `github-actions` | comma list of app slugs / app ids (check runs) and creator logins (statuses) whose results count |
| `IDO_PRODFIX_REPLAY_TTL_SECONDS` | 600 | replay cache TTL (Redis, `IDO_REDIS_URL`); the TTL used is never less than 2 × `IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS` |
| `IDO_PRODFIX_SENTRY_SERVER_PROJECTS` | "" | `<key id>:<sentry project id>` pairs whose Sentry errors may auto-merge (see "Origin"); empty = Sentry errors are always PR only |
| `IDO_PRODFIX_RELEASE_MAX_BEHIND` | 50 | max commits the error's release may be behind the default branch head for auto-merge |
| `IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS` | 120 | per test run (wall clock and CPU) |
| `IDO_PRODFIX_SANDBOX_MEMORY_MB` | 1024 | address-space limit |
| `IDO_PRODFIX_TARBALL_MAX_BYTES` | 50 MB | repository download cap |
| `IDO_PROOF_MIN_LANDLOCK_ABI`, `IDO_PROOF_MAX_PROCESSES`, `IDO_PROOF_DISK_MB`, `IDO_PROOF_CGROUP_PARENT`, `IDO_PROOF_JAIL_UID`/`_GID`, `IDO_PROOF_PYTHON`, `IDO_PROOF_NODE` | see docs/proof.md | the shared jail's host settings |

Model calls go through the normal budget guard (`IDO_MAX_USD_*`) and the
team plan check, with roles `fix` and `verifier`.

## Per repository (`.ido.yml`)

```yaml
prodfix:
  auto_merge: true                                     # opt in (default false)
  test_command: "python -m pytest -q -p no:cacheprovider tests"
  required_checks: ["test"]                            # CI checks that must pass
  required_check_apps: ["github-actions"]              # who may produce them
  risky_paths: ["src/ledger/*"]                        # adds to the built-in list
```

## Statuses (`production_incidents.status`)

`received` → `diagnosing` → `pr_open` (waiting for CI) → `merged`, or
`needs_human` (PR open, a gate failed; reason in `decision`), or `failed` (no
PR: no frame mapped, no safe fix, validation failed). `rate_limited`: over the
daily cap.

## Threat model

Who can attack, and what stops them:

| Attacker / input | Goal | Defence |
|---|---|---|
| anyone on the internet | file fake errors, start fix jobs (model spend), DoS | per-repository HMAC key; the repo comes from the key; body size cap; rate limits after the signature (per key, per installation); per-repo daily cap; dedupe by fingerprint; feature off by default |
| a sender holding repo A's secret | file errors for repo B | the key decides the repository; a body naming B gets 400; B's key id with A's secret gets 401 |
| a captured, valid delivery | replay it | signed timestamp, 5-minute window, Redis replay cache shared by all workers on signature and delivery id (Sentry: unsigned timestamp, so window + replay cache + fingerprint dedupe) |
| anyone with a public browser / mobile Sentry DSN | point frames at any file (and claim `platform: "python"`) to get a "fix" merged | `trusted_origin`: every Sentry delivery is PR only (opt-in per-project exception, off by default); release must be on the default branch, recent, with unchanged frame files; every frame file:line must exist there |
| a fix that edits tests, fixtures, config modules, imports, decorators or constants | weaken what CI checks, or change behaviour app-wide with a one-line diff | `fix_not_in_tests`, `no_risky_paths` (config modules), `no_sensitive_constructs` |
| an error naming an old ancestor release | have Ido "fix" code that has since changed | `release_fresh`: at most 50 commits behind, frame files unchanged since |
| a test named like a module (`tests/pytest.py`, `json.py`, `conftest.py`, `*.pth`) | fake the proof, make CI pass without running tests | test naming + no shadowing names (`ido.prodfix.testpaths`) |
| a test that reads the fixed file's text | "prove" a fix without exercising it | dd-proof allowlist + no source reading (`test_vetted` gate) |
| another GitHub App posting a green "ci" check | satisfy the required checks | only runs from the expected app ids / slugs count |
| a database dump | read webhook secrets | secrets Fernet-encrypted under `IDO_PRODFIX_SECRETS_KEY`, which is only in the server environment |
| unauthenticated flood behind the proxy | lock out real senders via the per-IP limit | no limit on the socket peer; per-IP only from a trusted proxy header |
| end-user text in the error message | prompt-inject the fix model | message cut to 500 characters, all inputs wrapped as untrusted data; whatever the model writes still has to pass the gates below |
| a malicious generated test (or repo test) | steal keys, reach the network, escape, fork-bomb, outlive the run | the shared jail (Landlock: read-only repo, scratch only, own `/proc/self` only; seccomp: no sockets, no setsid/ptrace; NPROC/CPU/memory/file limits; scrubbed env; group kill); fail closed without the jail |
| a test that games the proof | fail once, then pass (marker file) | a fresh read-only copy and scratch per run |
| a model-chosen path | write outside the repo (`../`, `/etc`, symlink) | `repo_path_problem` + `safe_join` before every read, patch or write |
| a fix that edits tooling | run code in CI / on developer machines (scripts, hooks, Makefile, CI, manifests, lockfiles, `conftest.py`, `setup.py`) | `source_files_only` hard gate, plus `fix_in_stack_frames` and `no_risky_paths` |
| an overconfident model | push a weak fix over the threshold | self-rating weight 0; proof, repo tests and verifier are required to reach 0.90 |
| a large change hidden in the test | slip past `diff_small` | the test's lines count |
| CI that "passes" by not running | `skipped`/`neutral` required checks, or no checks | named required checks are mandatory; only `success` passes |
| someone pushing to the fix branch | get unproven code merged | head must equal Ido's commit; re-checked right before merge; merge pinned with `sha=` |
| an operator emergency | stop merges now | live database kill switch on every decision; env var as hard off |
| a bad merge | undo it without losing others' work | revert branch reverse-applies the merged patch |

Residual risks (accepted, documented):

- The generated test also runs in the repository's **own CI** on the
  `ido/fix/prod-*` branch, before any human has looked at it. Keep deploy and
  other sensitive CI secrets in GitHub environments restricted to protected
  branches, so a fix branch's CI run never receives them. This is the same
  exposure as any bot-opened branch.
- The jail shares the host kernel; a kernel exploit escapes it. For hostile
  multi-tenant use, run the worker in a VM or add the Docker backend of
  docs/proof.md around it.
- The rate limits are per API process (the replay cache is shared in Redis).
- JavaScript source coercion has more forms than the vetting refuses
  (e.g. passing a function where a string is expected); the verifier and
  the human reading the PR are the last line. A repository module that
  itself hands out its own source is reachable from the test.
- Ido only ever creates new refs under the fix prefix, and merges only with
  the head sha pinned to the commit it proved.

## Limits (not done yet)

- The jail needs Linux 6.12+ with Landlock (ABI 6) by default; elsewhere
  proofs never run (fail closed) and nothing is auto-merged.
- Python and JavaScript regression tests only; the test runs with the
  worker's interpreter (the worker image needs `pytest`; `node` for JS), not
  the repo's own dependency set. A repo whose tests need extra packages gets
  `existing_tests: failed`, which keeps it below the threshold (safe, but no
  auto-merge).
- One file per fix. No GitLab/Bitbucket.
- The score weights are priors; see "Calibration" above.
- No dashboard page yet; incidents are in the table and the audit log.

Demo: `docs/PRODFIX_DEMO.md`. Tests: `tests/unit/test_prodfix.py`,
`tests/integration/test_prodfix_flow.py`, and one regression test per
security-review finding in `tests/integration/test_prodfix_review_fixes.py`
(first review) and `tests/integration/test_prodfix_fix2.py` (second review).
