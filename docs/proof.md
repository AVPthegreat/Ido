# Proof-carrying findings

Every other AI reviewer posts opinions. With proof switched on, Ido posts a **failing test** with
each serious bug it can prove: run one command, watch it fail; fix the bug, watch it pass.

```
⚠️ HIGH · correctness · ✅ PROVEN — Refund can exceed what is left of the charge

max() returns the larger amount, so a refund can exceed the charge.

Proof: this test fails on the PR head (c0ffee0), with AssertionError.
    from shop.refund import refundable

    def test_refund_never_exceeds_what_is_left_of_the_charge():
        assert refundable(1000, 400, 900) == 600
Reproduce: save it as `test_ido_proof_f_3k7qd.py` at the repository root, then run
`python -m pytest -q test_ido_proof_f_3k7qd.py`. It passes once the bug is fixed.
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
3. The test is written at the root of the read-only copy and run in the **sandbox** (below) with
   the same command the comment shows.
4. Verdict, from machine-readable test records (Ido's pytest plugin / node reporter, not from
   free text):

| Status | When | Effect |
|---|---|---|
| `proven` | a test failed **in its body** with the exception the model named (normally `AssertionError`), and no failure is an import / syntax / name error, a missing file, a blocked socket or a fixture/setup error | the comment gets `✅ PROVEN`, the test and the command; the summary counts it |
| `not_proven` | every test passed: the bug was not reproduced | the finding is posted exactly as before |
| `error` | timeout, collection or import error, the wrong exception, no test, the model declined or failed, the snapshot failed | the finding is posted exactly as before |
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
| `IDO_PROOF_TIMEOUT_SECONDS` | `60` | wall clock per test run (CPU limit is the same) |
| `IDO_PROOF_MEMORY_MB` | `1024` | address-space limit (jail) / memory limit (docker) |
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
The proof stage also skips a finding when the review's own deadline is closer than one test run.

## The sandbox

Running a stranger's code is the risk here, so the sandbox fails closed: if it cannot be set up,
nothing runs and every candidate is recorded as `skipped` with the reason.

**`jail` (default)**: `src/ido/proof/_jail.py`, a stdlib-only helper that locks itself down and
then `exec`s the test command, so every process the test starts inherits all of it:

- **Clean environment**: only `PATH`, `HOME`/`TMPDIR` (the scratch dir), locale and the runner's
  own variables. No `IDO_*`, no keys, no tokens.
- **Landlock** (Linux 5.13+, unprivileged): the file system becomes the read-only repository copy,
  the interpreter, system libraries and `/etc/ssl`, plus **one** writable scratch dir. Everything
  else cannot be opened, including the worker's `/proc/<pid>/environ`, `.env` files, keys and
  `/var/run/docker.sock`. On Landlock ABI 4+ TCP bind/connect are denied; on ABI 6+ signals and
  abstract unix sockets cannot leave the jail.
- **seccomp**: `socket(2)` fails for every address family (no network at all, not even unix
  sockets); `ptrace`, `process_vm_readv/writev`, `io_uring`, `bpf`, `perf_event_open`, keyrings,
  `setsid` and `setpgid` fail. Other syscall ABIs (i386, x32) are killed.
- **Limits**: wall clock and CPU seconds (`IDO_PROOF_TIMEOUT_SECONDS`), address space
  (`IDO_PROOF_MEMORY_MB`), 16 MB per written file, 256 open files, a small process margin (fork
  bombs stop), no core dumps, `no_new_privs`. The whole process group is killed at the deadline.
- **Output cap**: stdout and stderr go to one size-capped file, never into the worker's memory.

Without Landlock (old kernels) the jail refuses to run unless `IDO_PROOF_REQUIRE_LANDLOCK=false`,
which keeps the network and environment isolation but **not** the file-system isolation. Do not
turn it off on a host that holds secrets in files readable by the worker's user.

**`docker`**: a throwaway container per test: `--network none`, `--read-only` root, all
capabilities dropped, `no-new-privileges`, user `nobody`, memory / CPU / pids limits, the
repository mounted read-only, a 64 MB `/tmp` tmpfs. Use it where the worker may run containers
(not inside the default Compose deployment, which has no docker socket and should not get one).

## Where the result goes

- `findings.proof_status` and `findings.proof` (migration `proof_0001`): status, reason, test code,
  test file, command, expected exception, head sha, model, prompt version, cost, the runner
  (backend, isolation layers applied, exit code, timeout, duration, capped output) and the
  per-test records.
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
# by hand: the fixture test fails on the buggy code and passes on the fixed code
cd tests/fixtures/proof/py_shop/head && cp ../proof_case.py test_ido_proof_demo.py \
  && PYTHONPATH=src python -m pytest -q test_ido_proof_demo.py; rm test_ido_proof_demo.py
```

On a live install: set `IDO_PROOF_ENABLED=true` on the worker, add `proof: true` to `.ido.yml` on
the default branch, open a PR with a planted bug (for example `max` instead of `min` in a refund
cap) and wait for the review: the high finding carries `✅ PROVEN`, the test and the command.

## Limits (honest list)

- Python, JavaScript and TypeScript only. Other languages are `skipped` without a model call.
- The sandbox has the standard library plus pytest / Node built-ins, not the repository's own
  dependencies: a test that needs Django, a database or a package not installed cannot prove
  anything (the model is told to decline, and an `ImportError` never counts as proof).
- The model is told to assert the correct behaviour; Ido checks that the test fails on the head
  with the named exception, but not that it would pass after a fix (no fixed code exists yet). The
  test is posted verbatim so the developer judges it, and proven precision on the benchmark
  measures how often `PROVEN` is right.
- One model call per attempt, no retries: a broken test is `error`, not a second try.
- The PR's own `conftest.py` and pytest settings are honoured (as `python -m pytest` would honour
  them; only `addopts` is reset), and the PR's code runs inside the jail. A PR author can therefore
  make a proof test fail on purpose. That can only make Ido claim a bug in that same PR; it cannot
  reach the worker, the network or another repository.
