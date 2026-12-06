# Proof-carrying findings

Every other AI reviewer posts opinions. With proof switched on, Ido posts a **failing test** with
each serious bug it can prove: it fails on the PR head and passes on the base commit. Run one
command, watch it fail; fix the bug, watch it pass.

```
⚠️ HIGH · correctness · ✅ PROVEN — Refund can exceed what is left of the charge

max() returns the larger amount, so a refund can exceed the charge.

Proof: this test fails on the PR head (c0ffee0) with AssertionError and passes on the base (ba5eba5).
    from shop.refund import refundable

    def test_refund_never_exceeds_what_is_left_of_the_charge():
        assert refundable(1000, 400, 900) == 600
Review the test before running it. Reproduce: save it as `test_ido_proof_f_3k7qd.py` at the
repository root, then run `python -m pytest -q test_ido_proof_f_3k7qd.py`. It passes once the bug
is fixed.
```

## How it works

For each finding a review is about to post with severity **high or critical** (after the gate,
the verifier and the judge), up to the per-review caps:

1. Ido downloads the repository at the PR head (GitHub tarball, at most 50 MB) into a temp dir.
   Extraction keeps regular files only (no symlinks, devices, `..` paths or `.git`), then the copy
   is made read-only.
2. The **ProofAgent** (`src/ido/llm/prompts/proof.md`, model `IDO_LLM_MODEL_PROOF`) gets the
   finding, the file at the head and the repository layout, and returns one small test in the
   project's normal framework: pytest for Python, `node:test` for JavaScript, `node:test` with
   `--experimental-strip-types` for TypeScript. It may also answer "cannot prove" (needs a
   database, the network, a third-party package...).
3. The draft is **vetted** before anything runs (`check_draft`, see the threat model): a test that
   spawns processes, evaluates strings, touches the network, the environment, `ctypes` or files
   outside the repository is refused (`error`, nothing runs).
4. The test is written at the root of the read-only copy and run in the **sandbox** (below).
   Python runs through Ido's own wrapper (`support/ido_proof_pytest_run.py`) in isolated mode with
   the PR's `conftest.py` and pytest settings switched off; JavaScript runs with `node --test`.
5. **Control run**: a test that fails on the head runs again on the **base commit** (a second
   archive download, only when needed). It must **pass** there. When the base has no such code
   path (the file or function is new in the PR: the base run fails with an import / attribute /
   name error), the head failure must be an `AssertionError`, or the bug's exception raised from a
   stack frame in the finding's file.
6. Verdict, from machine-readable test records written to an Ido-owned result channel (not from
   free text), cross-checked with the runner's exit code:

| Status | When | Effect |
|---|---|---|
| `proven` | on the head a test failed **in its body** with the exception the model named (normally `AssertionError`; any other exception must come from the finding's file), the runner exited 1, no failure is an import / syntax / name error, a missing file, a blocked socket or a fixture/setup error, **and** the same test passes on the base commit (or the code is new, see step 5) | the comment gets `✅ PROVEN`, the test and the command; the summary counts it |
| `not_proven` | every test passed on the head (the bug was not reproduced), or the test fails on the base commit too (the bug is not new in this PR) | the finding is posted exactly as before |
| `error` | timeout, scratch quota, collection or import error, the wrong exception, records that disagree with the exit code, no test, the test was refused by the vetting, the model declined or failed, a snapshot failed, no base commit, an inconclusive control run | the finding is posted exactly as before |
| `skipped` | not attempted: caps reached, language without a runner, sandbox unavailable | the finding is posted exactly as before |

**A failed proof never drops or weakens a finding.** Proof only ever adds evidence.

## Switching it on

Two switches, both off by default:

1. Server: `IDO_PROOF_ENABLED=true` (the operator pays for the model calls and runs the code).
2. Repository: `proof: true` in `.ido.yml` on the **default branch** (a pull request cannot opt
   its own review in; see [configuration.md](configuration.md)).

| Setting | Default | Meaning |
|---|---|---|
| `IDO_PROOF_ENABLED` | `false` | server switch |
| `IDO_PROOF_SANDBOX` | `jail` | `jail` (local, unprivileged) or `docker` |
| `IDO_PROOF_REQUIRE_LANDLOCK` | `true` | jail: refuse to run without file-system isolation |
| `IDO_PROOF_MIN_LANDLOCK_ABI` | `6` | jail: lowest Landlock ABI accepted (6 = Linux 6.12+, signal and abstract-socket scoping); below it proofs are `skipped` and the worker logs it once |
| `IDO_PROOF_TIMEOUT_SECONDS` | `60` | wall clock per test run (CPU limit is the same); a proof needs up to two runs |
| `IDO_PROOF_MEMORY_MB` | `1024` | address-space limit per process (jail) / `memory.max` (jail with a cgroup) / memory limit (docker) |
| `IDO_PROOF_DISK_MB` | `64` | everything the test writes to its scratch dir together (jail: checked every 20 ms; docker: tmpfs size) |
| `IDO_PROOF_MAX_PROCESSES` | `16` | new processes/threads the test may start (jail: `RLIMIT_NPROC` margin; cgroup / docker pids: 4x, threads count there) |
| `IDO_PROOF_CGROUP_PARENT` | empty | jail: a delegated cgroup v2 directory (`memory` and `pids` in its `cgroup.subtree_control`); each run gets a leaf with `memory.max`, `memory.swap.max=0`, `pids.max`, killed with `cgroup.kill`. Set but unusable = nothing runs |
| `IDO_PROOF_JAIL_UID` / `_GID` | empty | jail: run the test as this separate uid:gid (the worker must run as root; the image ships `idoproof`, 10002). Set but impossible = nothing runs |
| `IDO_PROOF_MAX_ATTEMPTS` | `3` | findings proved per review (each attempt = 1 model call + 1 run) |
| `IDO_PROOF_MAX_USD_PER_REVIEW` | `0.10` | model spend on proofs per review; `0` = no proof calls |
| `IDO_PROOF_OUTPUT_BYTES` | `8000` | runner output kept on the finding |
| `IDO_PROOF_SNAPSHOT_MAX_MB` | `50` | repository archive cap |
| `IDO_PROOF_PYTHON` | the worker's Python | interpreter with pytest for Python proofs (the image ships `/opt/proof/bin/python`) |
| `IDO_PROOF_NODE` | `node` | Node.js 22+ for JS/TS proofs |
| `IDO_PROOF_DOCKER_IMAGE_PYTHON` / `_NODE` | empty | docker backend: images to run in (e.g. `node:22-alpine`; the Python image needs pytest) |
| `IDO_LLM_MODEL_PROOF` | `anthropic/claude-sonnet-5-5` | ProofAgent model |

The proof calls go through the review's budget guard like every other agent (role `proof` in
`/api/v1/stats/spend`), so the review, day and month caps still apply on top of the proof cap.
The proof stage also skips a finding when the review's own deadline (both pipelines) is closer
than two test runs (head + control).

## The sandbox

Running a stranger's code is the risk here, so the sandbox fails closed: if it cannot be set up,
nothing runs and every candidate is recorded as `skipped` with the reason.

**`jail` (default)**: `src/ido/proof/_jail.py`, a stdlib-only helper that locks itself down and
then `exec`s the test command, so every process the test starts inherits all of it:

- **Clean environment**: only `PATH`, `HOME`/`TMPDIR` (the scratch dir), locale and the runner's
  own variables. No `IDO_*`, no keys, no tokens.
- **Landlock ABI 6+** (Linux 6.12+, unprivileged): the file system becomes the read-only
  repository copy, the interpreter, system libraries and `/etc/ssl`, plus **one** writable scratch
  dir. Everything else cannot be opened, including the worker's `/proc/<pid>/environ`, `.env`
  files, keys and `/var/run/docker.sock`. TCP bind/connect are denied, and signals and abstract
  unix sockets cannot leave the jail. A kernel below `IDO_PROOF_MIN_LANDLOCK_ABI` (default 6)
  fails closed.
- **seccomp**: `socket(2)` fails for every address family (no network at all, not even unix
  sockets); `ptrace`, `process_vm_readv/writev`, `io_uring`, `bpf`, `perf_event_open`, keyrings,
  `setsid`, `setpgid` and `setns` fail. So does every call that changes **file metadata**
  (`chmod`/`fchmod`/`fchmodat`/`fchmodat2`, `chown`/`fchown`/`lchown`/`fchownat`, the `setxattr`
  and `removexattr` families, `utime`/`utimes`/`utimensat`/`futimesat`), because Landlock does not
  cover metadata; `kill()` with a negative pid (`-1` or another process group);
  `pidfd_send_signal` and `rt_(tg)sigqueueinfo`; and `unshare`/`clone` with `CLONE_NEWUSER`
  (`clone3` gets `ENOSYS`, so libc falls back to `clone`, whose flags seccomp can read). Other
  syscall ABIs (i386, x32) are killed.
- **Limits**: wall clock and CPU seconds (`IDO_PROOF_TIMEOUT_SECONDS`), address space per process
  (`IDO_PROOF_MEMORY_MB`), at most `IDO_PROOF_DISK_MB` (64 MB) in the scratch dir and 4096 files
  (a watchdog checks every 20 ms and kills the run; a fast writer can overshoot by what it writes
  in one interval, tens of MB, never the disk), files up to min(16 MB, the disk cap), 256 open
  files, 16 new processes/threads (`IDO_PROOF_MAX_PROCESSES`), no core dumps, `no_new_privs`.
  With `IDO_PROOF_CGROUP_PARENT` the run also gets its own cgroup (`memory.max` for the whole
  tree, `pids.max`). The whole process group is killed at the deadline.
- **Separate uid** (optional, `IDO_PROOF_JAIL_UID`): when the worker runs as root, the jail drops
  to an unprivileged uid with nothing of its own before anything else, so even a hole in the
  layers above meets ordinary Unix permissions. The Docker image ships `idoproof` (10002) for this;
  the image's default `USER ido` cannot switch users, so this needs a root worker.
- **Output cap**: stdout and stderr go to one size-capped file, never into the worker's memory.
- **Result channel**: test records go to a file Ido opens **outside** every allowlisted path and
  hands to the runner only as an inherited descriptor (`IDO_PROOF_RESULT_FD`); the jail cannot
  open, replace or pre-plant it by path, and nothing in the scratch dir is read as a result.

`IDO_PROOF_REQUIRE_LANDLOCK=false` runs without the Landlock checks (any ABI), which keeps the
network and environment isolation but **not** the file-system isolation. Do not turn it off on a
host that holds secrets in files readable by the worker's user.

**`docker`**: a throwaway container per test: `--network none`, `--read-only` root, all
capabilities dropped, `no-new-privileges`, user `nobody`, memory / CPU / pids limits, the
repository mounted read-only, `/tmp` and the scratch dir on tmpfs of `IDO_PROOF_DISK_MB`, the
result channel a separate Ido-owned mount. Use it where the worker may run containers (not inside
the default Compose deployment, which has no docker socket and should not get one).

## Where the result goes

- `findings.proof_status` and `findings.proof` (migration `proof_0001`): status, reason, test code,
  test file, command, expected exception, head sha, model, prompt version, cost, the runner
  (backend, isolation layers applied, exit code, timeout, duration, capped output), the
  per-test records and `control` (base sha, outcome `passed_on_base` / `no_base_code_path` /
  `not_proven` / `error` / `unavailable`, the base run's exit code and reason).
- A `proof` gate check per finding (`pass` = proven, `warn` = not proven / error, `skipped`).
- Audit trail: one `finding_proof` event per finding and one `proof_stage_completed` event per
  review (candidates, attempted, proven, not_proven, error, skipped, cost, duration);
  `reviews.models.proof` holds the same summary.
- API: `proof` on every finding in `/api/v1/findings` and `/api/v1/pull-requests/{id}/findings`
  ([api.md](api.md)).
- Bench: `ido bench` with `IDO_PROOF_ENABLED=true` reports **proven precision** (proven comments
  that match a known bug / proven comments), **proven share** (proven / posted: comments a
  developer can check with one command) and proof rate (proven / attempted) in a
  "Proof-carrying findings" table (`src/ido/bench/metrics.py::proof_metrics`).

## Try it in 5 minutes (offline, no model key)

```bash
uv sync
# the planted-bug fixtures: FAIL on the PR head (PROVEN), PASS after the fix, Python and JS
uv run pytest -q tests/integration/test_proof_stage.py tests/integration/test_proof_pipeline.py
# the sandbox: no network, no secrets from env or /proc, read-only repo, limits
uv run pytest -q tests/unit/test_proof_sandbox.py
# the security review's findings: metadata syscalls, ABI 6, signals, vetting, control run,
# disk / process caps, user namespaces (one class per finding)
uv run pytest -q tests/unit/test_proof_hardening.py
# by hand: the fixture test fails on the buggy code and passes on the fixed code
cd tests/fixtures/proof/py_shop/head && cp ../proof_case.py test_ido_proof_demo.py \
  && PYTHONPATH=src python -m pytest -q test_ido_proof_demo.py; rm test_ido_proof_demo.py
# ... and the same test passes on the fixed copy (the control run does this on the base commit)
cd ../fixed && cp ../proof_case.py test_ido_proof_demo.py \
  && PYTHONPATH=src python -m pytest -q test_ido_proof_demo.py; rm test_ido_proof_demo.py
```

On a live install: set `IDO_PROOF_ENABLED=true` on the worker, add `proof: true` to `.ido.yml` on
the default branch, open a PR with a planted bug (for example `max` instead of `min` in a refund
cap) and wait for the review: the high finding carries `✅ PROVEN`, the test and the command.

## Threat model

Who can attack a proof run, and what stops them:

| Attacker | Controls | Wants | Stopped by |
|---|---|---|---|
| PR author | the head code, its `conftest.py`, `sitecustomize.py`, `pytest.py`, `*.pth`, pytest ini / pyproject settings, PR text the model reads | reach the worker (secrets, other repos, network), or make Ido post a false `PROVEN` | the jail (all layers above); PR config files switched off (`-I`, repo appended after the stdlib, `--noconftest -c /dev/null -p no:cacheprovider`, plugin autoload off); the control run on the base, which the PR does not control |
| Prompt injection via the PR | what the ProofAgent writes | a test that runs a payload on a **maintainer's machine** once posted (`curl ... \| sh`, env exfiltration) while still failing on an assert | `check_draft` vetting (below) before anything runs; the comment says **"Review the test before running it."** |
| Test code inside the jail | everything a process can do | chmod/chown/touch files it cannot open, signal the worker or other groups, new user namespaces, fill the disk or memory, fork bombs, forge the result | seccomp metadata / signal / userns rules, Landlock ABI 6 scoping, the scratch quota, rlimits or cgroup, the Ido-owned result channel + exit-code cross-check |

The vetting refuses (Python, over the syntax tree) imports of `subprocess`, `socket`, `ssl`,
`urllib`, `http`, `requests`, `httpx`, `ctypes`, `multiprocessing`, `importlib`, `pickle`,
`shutil` and similar; `eval` / `exec` / `compile` / `__import__` / `getattr`-style indirection;
`os.system`, `popen`, `exec*`, `spawn*`, `fork`, `kill`, `os.environ` / `getenv`; dunder attribute
access; `sys.modules`; and `open()` / `Path()` on anything but a literal relative path inside the
repository. JavaScript (over the source text): `child_process`, `worker_threads`, `http` / `https`
/ `net` / `tls` / `dgram` / `dns` / `vm` modules, `fetch` and other network APIs, `process.env`
and other `process` internals, `eval` / `Function`, computed `import()` / `require()`, system or
`../` paths, and file-system writes. It is a denylist that stops a careless or injected payload; it
is not a sandbox, which is why the sandbox still runs every test and the comment asks for review.

What the control run does and does not give: on the base the code under test is the reviewed,
merged code, so "passes on the base" is not PR-controlled. On the head, the PR's own code runs
inside the test process and can still make a test fail on purpose, and code in that process can
write to the inherited result descriptor. That can only make Ido claim a bug **in that same PR**
(and only when the base has the code path and the test passes there); it cannot reach the worker,
the network or another repository. When the code is new in the PR there is no base to compare
with; then only an `AssertionError` or the bug's exception raised from the finding's own file
counts.

## Limits (honest list)

- Python, JavaScript and TypeScript only. Other languages are `skipped` without a model call.
- The sandbox has the standard library plus pytest / Node built-ins, not the repository's own
  dependencies: a test that needs Django, a database or a package not installed cannot prove
  anything (the model is told to decline, and an `ImportError` never counts as proof).
- The model is told to assert the correct behaviour; Ido checks that the test fails on the head
  with the named exception and passes on the base, but not that it would pass after a fix (no
  fixed code exists yet). The test is posted verbatim so the developer judges it, and proven
  precision on the benchmark measures how often `PROVEN` is right.
- The control run needs a second archive download and a second test run per proven finding.
- One model call per attempt, no retries: a broken test is `error`, not a second try.
- The PR's `conftest.py` and pytest settings are **not** applied inside the sandbox (the posted
  command, plain `python -m pytest`, does apply them on a developer's machine). A test that needs
  a fixture from `conftest.py` therefore errors instead of proving.
- The scratch quota is a watchdog, not a file system limit: a fast writer can overshoot by what it
  writes in 20 ms before the run is killed. A cgroup (`IDO_PROOF_CGROUP_PARENT`) caps memory for
  the whole process tree; without one, memory is capped per process (`RLIMIT_AS`) and by the
  process count.
- The vetting is a denylist; a determined injection could find an expression it does not
  recognise. That is why the sandbox does not trust it and the comment asks for a review.
