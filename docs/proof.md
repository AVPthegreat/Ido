# Proof-carrying findings

Every other AI reviewer posts opinions. With proof switched on, Ido posts a **failing test** with
each serious bug it can prove: it fails on the PR head and passes on the base commit. Run one
command (in a throwaway offline container), watch it fail; fix the bug, watch it pass. (Python
only: for JavaScript / TypeScript the comment says `PROVEN` and shows the failure output; the
test itself is in the dashboard, see the threat model.)

```
⚠️ HIGH · correctness · ✅ PROVEN — Refund can exceed what is left of the charge

max() returns the larger amount, so a refund can exceed the charge.

Proof: this test fails on the PR head (c0ffee0) with AssertionError and passes on the base (ba5eba5).
    from shop.refund import refundable

    def test_refund_never_exceeds_what_is_left_of_the_charge():
        assert refundable(1000, 400, 900) == 600
Review the test before running it. Save it as `test_ido_proof_f_3k7qd.py` at the repository
root, then run it in a throwaway container (no network, the repository mounted read-only):
    docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges -v "$PWD":/src:ro -w /src -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ido-proof-python:3.12 python -I -B -c 'import sys, pytest; sys.path += ["/src", "/src/src"]; sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--noconftest", "-c", "/dev/null", "-o", "addopts=", "--import-mode=append", "--rootdir=/src", "--confcutdir=/src", "test_ido_proof_f_3k7qd.py"]))'
It passes once the bug is fixed.
```

## Proofs never slow the review

The review comment is posted **first**, exactly as without proof (plus one summary line: "Proof
tests for N serious finding(s) are running in a sandbox; each comment is updated when its proof
finishes."). The proofs then run as **their own queued job** (`ido.proof.jobs.run_proof_job`,
RQ, only the review id on the queue, no retry):

- **Its own queue and worker.** Proof jobs go to the `proof` queue (`IDO_PROOF_QUEUE`), never a
  review queue. Run one extra worker for it: `IDO_WORKER_QUEUES=proof python -m ido.queue.worker`
  (`make proof-worker`; in Compose, `docker compose --profile proof up -d` starts the
  `proof-worker` service). The review worker (default `review,fix`) never takes a proof job, so
  a proof job that holds its worker for up to about 7 minutes (budget + RQ grace) never delays
  another tenant's review. Without a proof worker the proof jobs wait on the queue (the
  reviews are posted and unaffected) and are swept as "did not finish" after the budget + 180 s
  (see "No proof is ever stuck"). `ido check-config` says so (`WARNING`) when
  `IDO_PROOF_ENABLED=true` and no worker listens on the proof queue, and `/metrics` exports
  `ido_proof_queue_workers` (alert on 0).
- One job per review, within a time budget (`IDO_PROOF_JOB_BUDGET_SECONDS`, default 300 s; the
  RQ job timeout is the budget + 120 s). The budget counts **everything**: the repository
  download and the index build (measured), each model call (its worst case, reserved before
  it starts: see "The model call's worst case" below) and both test runs (head + control, `IDO_PROOF_TIMEOUT_SECONDS`
  each). When what is left cannot fit the next finding, the job **stops cleanly**: that finding
  and every later one are left untouched (no proof record, no edit) and counted as "not run"
  (`budget_stopped`, `budget_stopped_keys` in `reviews.models.proof`).
- **One run per review.** The `queued` -> `running` step is a single conditional
  `UPDATE ... WHERE models.proof.state = 'queued'` with its row count checked, so a second run of
  the same review (a duplicate enqueue, a manual re-run) does nothing.
- **No proof is ever stuck, and a healthy proof is never swept.** Every Ido worker (review or
  proof; `ido.queue.worker.IdoWorker`) sweeps when it starts and then every
  `IDO_PROOF_SWEEP_SECONDS` (default 300, min 60; RQ runs it between jobs, so an idle worker
  sweeps at least every ~7 minutes). The sweep (`ido.proof.jobs.sweep_stale_proofs`) closes:
    - a `running` row older than **max(the budget the job was queued with, this server's
      budget) + 180 s** (its worker was killed: OOM, SIGKILL, host restart; the RQ job timeout
      of budget + 120 s has passed). A deploy that changes the budget never shortens a live
      job's time;
    - a `queued` row **only** when no proof worker has been alive for longer than 180 s, or its
      RQ job (`proof-<review id>`) is no longer on the proof queue (and the row is older than
      180 s, since the RQ job is pushed just after the row is written). A row that is only
      waiting its turn (one proof worker, three reviews at once: job 3 waits ~600 s) is never
      closed. When Redis cannot be read, queued rows are left alone. "No proof worker since"
      is kept in Redis (`ido:proof:no_worker_since`), shared by every sweeper;
    - every `enqueue_failed` row.

  All times (`queued_at`, `started_at`, and the sweep's "now") come from the **database clock**
  (`clock_timestamp()` on Postgres), so a skewed host clock never makes a live job look stale.
  Each close is a compare-and-set on the state, so two sweepers never both act. Audited
  `proof_job_failed` (`was`: `running` / `queued` / `enqueue_failed`).
- **Who does the GitHub edit (bounded sweeps).** A sweep is two steps. Step 1, on **any**
  worker, only flips the row to `swept` in the database. Step 2 runs **only on a worker that
  serves the proof queue**: it claims each `swept` row (`swept` -> `failed`, compare-and-set) and
  sets that PR's summary line to "Proof tests did not finish". So a review worker never makes
  a GitHub call for a proof and stays free for reviews (chosen over doing the edits on every
  worker with a cap). If no proof worker runs, rows stay `swept` and the summary keeps
  "running" until one starts (`ido check-config` warns about the missing worker).
  Each step handles at most `IDO_PROOF_SWEEP_MAX_ROWS` rows (default 20) and the whole sweep
  stops after `IDO_PROOF_SWEEP_MAX_SECONDS` (default 30); the rest waits for the next sweep.
  For a **suspended or removed installation, a removed tenant, or a repository removed from
  the installation**, step 2 fixes the state but makes no GitHub call (audited
  `proof_summary_skipped_inactive`). A GitHub problem leaves the summary as posted (audited
  `proof_summary_update_failed`); the row is `failed` anyway.
- **A swept job never contradicts the sweep.** Every state write the job makes after its claim
  is a compare-and-set on `state = 'running'`: a progress write right before each comment edit,
  then the final `done`. When one fails, a sweep closed the job: it makes **no further GitHub
  edit** (no PROVEN badge, no final count), stops spending at once, and audits
  `proof_job_lost_to_sweep`. A crash is recorded the same way (`failed` only if the row was
  still `queued`/`running`; then the summary says "did not finish"). A late job finds the row
  `swept`/`failed` and does nothing.
- **Index.** The sweep query uses the partial expression index `ix_reviews_proof_open` on
  `models #>> '{proof,state}'` for `queued` / `running` / `enqueue_failed` / `swept` (alembic
  `proof_0002`; `CREATE INDEX CONCURRENTLY` on Postgres, so it is safe while the API serves
  traffic; an INVALID index left by a cancelled build is dropped and rebuilt on the next run;
  `json_extract` on SQLite).
- **Paused: the sweep does nothing.** With `IDO_PAUSED=true` no worker sweeps: zero GitHub
  writes and zero state changes (the kill switch means zero posts, docs/security.md).
- **Paused.** With `IDO_PAUSED=true` the job is `cancelled` before it builds a model router:
  nothing is spent and no comment is edited (audited `proof_job_skipped_paused`). The one
  GitHub write is the summary line, which becomes "Proof tests were cancelled (the server is
  paused)" instead of saying "running" forever. The same holds when proof was switched off
  ("proof is switched off").
- **The PR moved on.** Right before each comment edit the job reads the PR head. If the PR has
  new commits since the reviewed sha, the comment is still edited but labelled: the badge reads
  `✅ PROVEN on commit abc1234` and a line says the PR has newer commits and the proof was not
  re-run on them. It is never shown as PROVEN on the current code. (Chosen over skipping the
  edit: the proof is still true for the reviewed commit, and the new push gets its own review
  and its own proofs.) If the head cannot be read, the label says Ido could not check it.
  After the last edit the head is read **once more** (the stage keeps min(20 s, budget / 10) of
  its budget for this and the summary edit; when RQ would end the job within 30 s the re-check
  is skipped, audited `proof_head_recheck_skipped`, and the job still writes `done` and the
  final count): when a push landed while the job ran,
  the comments edited as current are relabelled the same way (audited
  `proof_comment_relabelled`; an unreadable head here changes nothing, since each of those
  edits saw the reviewed head just before).
- **The summary's final count.** When the job ends, the summary line "Proof tests for N serious
  finding(s) are running..." is replaced with the result, e.g. "Proof tests finished: 2 of 3
  proven." (plus "1 not run (the proof time budget ran out)" or the stale-commit note when they
  apply). A job that crashes or is found stale sets "Proof tests did not finish; every finding
  stays exactly as posted." A cancelled (paused / switched off) job says "Proof tests were
  cancelled (...)". A failed summary edit is audited (`proof_summary_update_failed`) and changes nothing else.
- As each proof finishes, its posted inline comment is **edited** in place. The comment is
  found by its GitHub id, recorded per finding right after the review posts
  (`findings.inline_comment_id`, migration `proof_0003`; `poster.inline_comment_ids` uses
  the ids only when the listed comments match what was posted, one for one). Only a finding
  without a recorded id (an older review) falls back to the finding key in the comment
  footer (`comment_key`): the footer must be the comment's last block (`_cap` keeps it there
  when it cuts), code blocks are ignored except the guard fallback's final one, a second
  footer-looking line with another key (model text) means no match, and a comment another
  finding owns by id is never taken. `PROVEN` adds the `✅ PROVEN` badge and the proof block,
  `not_proven` adds one line. If the edit fails, a **reply** with the proof is added under the
  comment instead. Errors, skips, a budget that runs out, a GitHub problem or a job that dies
  leave the comment **exactly as posted**: a proof never removes or delays a finding.
- The head tree is indexed **once per review** (`HeadIndex`): the module
  table and the whole-tree patch scan, which takes about 7 s at 20k files on the dev server
  (45 s was measured on the final check when it ran once per finding), are built before the
  first test is written and reused for every finding. `HeadIndexCache` keys it by head sha,
  the resolved tree path **and** a fingerprint of the tree (`tree_fingerprint`: every entry's
  path and kind, each file's size, mtime, ctime, inode and mode, each directory's mode, each
  symlink's target, and a sha256 of the body of every `.py` file the index reads, up to the
  index's own 2 MB size cap). The bodies make a same-size, same-mtime edit visible on file
  systems with a coarse ctime. Cost, measured on the dev server (20k files, 10k of them
  1.6 KB `.py`, warm cache): about 375 ms per lookup without the bodies, 505-545 ms with
  them (+~150 ms, once per finding). The fingerprint is checked on every lookup: a tree whose
  content changed (same sha, same path) gets a new index, so a cached index never stands in
  for other content. Only the stage's own root-level proof test files (`test_ido_proof_*.py`,
  `ido_proof_*.test.m[jt]s`) are left out, since the index is of the pristine head. prodfix
  (docs/prodfix.md) never uses this cache.
- A review that posts nothing (`ido review-local`, `ido bench`) has no comment to wait on: there
  the proofs still run inline, straight after the findings are stored.
- State: `reviews.models.proof.state` = `queued` (with `queued_at`) / `running` (with
  `started_at`) / `done` / `cancelled` (proof was switched off, or the server paused, before the
  job ran) / `swept` (closed by a sweep in the database; a proof worker reports it and moves it
  to `failed`) / `failed` (crash, or swept and reported: stale run, stale queue, never queued) /
  `enqueue_failed` (the review stands; audited; swept to `failed`).
  Audit events: `proof_job_queued`, `proof_comment_updated` / `_replied` / `_missing` /
  `_failed`, `proof_comment_relabelled` / `_relabel_failed`, `proof_summary_updated` /
  `_update_failed` / `_skipped_inactive`, `proof_job_skipped_paused`, `proof_job_failed`,
  `proof_job_lost_to_sweep`, `proof_head_recheck_skipped`.

Timings (6 Dec 2026, dev server, jail sandbox, fake LLM and GitHub, 3 serious findings;
`uv run python scripts/proof_timing.py --files N --findings 3`):

| Head tree | Proof OFF: comment posted | Before: proof ON, comment posted | After: proof ON, comment posted | After: all proofs done (background) |
|---|---|---|---|---|
| 21 files | 0.17 s | 1.2-1.7 s | 0.13 s | 1.9 s |
| 19,940 files | 0.14 s | 20.5-27.5 s | 0.13 s | 17.6 s |

## How it works

For each finding a review posted with severity **high or critical** (after the gate, the
verifier and the judge), up to the per-review caps:

1. Ido downloads the repository at the PR head (GitHub tarball, at most 50 MB) into a temp dir.
   Extraction keeps regular files only (no symlinks, devices, `..` paths or `.git`), then the copy
   is made read-only and its Python tree is indexed once for the posting rules.
2. The **ProofAgent** (`src/ido/llm/prompts/proof.md`, model `IDO_LLM_MODEL_PROOF`) gets the
   finding, the file at the head and the repository layout, and returns one small test in the
   project's normal framework: pytest for Python, `node:test` for JavaScript, `node:test` with
   `--experimental-strip-types` for TypeScript. It may also answer "cannot prove" (needs a
   database, the network, a third-party package...).
3. The draft is checked for being runnable (`check_draft`: not empty, the right language, no
   markdown fence), then **vetted for posting** against a small grammar (`ido.proof.vet`, see the
   threat model). The vetting decides only whether the test's **code** may appear in the PR
   comment; a test outside the grammar still runs (the sandbox is the security boundary).
4. The test is written at the root of the read-only copy and run in the **sandbox** (below).
   Python runs through Ido's own wrapper (`support/ido_proof_pytest_run.py`) in isolated mode with
   the PR's `conftest.py` and pytest settings switched off; JavaScript through Ido's node runner
   (`support/ido_proof_node_run.mjs`), which does what `node --test` does.
5. **Control run**: a test that fails on the head runs again on the **base commit** (a second
   archive download, only when needed). It must **pass** there. When the base has no such code
   path (the file or function is new in the PR: the base run fails with an import / attribute /
   name error), the head failure must be an `AssertionError`, or the bug's exception raised from a
   stack frame in the finding's file.
6. Verdict, from machine-readable test records written to an Ido-owned result channel (not from
   free text), cross-checked with the runner's exit code:

| Status | When | Effect |
|---|---|---|
| `proven` | on the head a test failed **in its body** with the exception the model named (normally `AssertionError`; any other exception must come from the finding's file), the runner exited 1, no failure is an import / syntax / name error, a missing file, a blocked socket or a fixture/setup error, **and** the same test passes on the base commit (or the code is new, see step 5) | the comment gets `✅ PROVEN`; the summary counts it. A Python test inside the postable grammar is shown with the containerised command (unless the head tree ships its own pytest / conftest / site hooks) and "Review the test before running it."; any other test is **never posted**: the comment shows the failure output only and says the test is stored and available on request in the dashboard (API: `proof.shareable`, `proof.vet_reason`, `proof.grammar_ok`, `proof.command_withheld`). JavaScript / TypeScript test code is never posted |
| `not_proven` | every test passed on the head (the bug was not reproduced), or the test fails on the base commit too (the bug is not new in this PR) | the finding is posted exactly as before |
| `error` | timeout, scratch quota, collection or import error, the wrong exception, records that disagree with the exit code, no test, the model declined or failed, a snapshot failed, no base commit, an inconclusive control run | the finding is posted exactly as before |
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
| `IDO_PROOF_NODE` | `node` | Node.js 22+ for JS/TS proofs (Node 24+ needs `IDO_PROOF_MEMORY_MB` of at least 1536: see "Node version and IDO_PROOF_MEMORY_MB") |
| `IDO_PROOF_DOCKER_IMAGE_PYTHON` / `_NODE` | empty | docker backend: images to run in (e.g. `node:22-alpine`; the Python image needs pytest) |
| `IDO_PROOF_DOCKER_RUNTIME` | empty | docker backend: the OCI runtime (`docker run --runtime=`). Empty = Docker's default (runc), `runc`, or `runsc` (gVisor, see below). Anything else: Ido refuses to start. `runsc` set but not listed by `docker info` = nothing runs |
| `IDO_LLM_MODEL_PROOF` | `anthropic/claude-sonnet-5-5` | ProofAgent model |
| `IDO_PROOF_JOB_BUDGET_SECONDS` | `300` | time budget of the proof job that runs after the review is posted (minimum 30) |
| `IDO_PROOF_QUEUE` | `proof` | RQ queue of the proof job; served by a separate worker with `IDO_WORKER_QUEUES=proof`. Never put it in the review worker's queues |
| `IDO_PROOF_SWEEP_SECONDS` | `300` | how often every worker sweeps proof jobs that can no longer finish (min 60) |
| `IDO_PROOF_SWEEP_MAX_ROWS` | `20` | most rows one sweep closes, and most it reports on GitHub |
| `IDO_PROOF_SWEEP_MAX_SECONDS` | `30` | a sweep stops after this long; the rest waits for the next one |

The proof calls go through the review's budget guard like every other agent (role `proof` in
`/api/v1/stats/spend`), so the review, day and month caps still apply on top of the proof cap.
The proof job continues the review job's budget (a retried job keeps what it spent). It stops
when its time budget cannot fit the next finding (the model call's worst case + two test
runs, after the download and index build); in review-local / bench mode the review's deadline
plays that role.

### The model call's worst case

The proof role gets **its own client with no transport retries and no fallback model**
(`ido.llm.router.proof_client`: `max_retries=0`, `fallback_model=""`, whatever
`IDO_LLM_MAX_RETRIES` and `IDO_LLM_FALLBACK_MODEL` say for the other roles). One ProofAgent call
is then at most 2 provider calls (the first, and the one repair re-ask the client makes on a
contract violation), each capped at `IDO_LLM_TIMEOUT`, so the budget reserves exactly
`2 x IDO_LLM_TIMEOUT` (`PROOF_MODEL_CALLS`) before each call. This was chosen over reserving the
retrying client's true worst case ((retries + 1) attempts + backoff, twice with a fallback, all
doubled by the repair re-ask: over 12 minutes with the defaults), which would not fit one
finding in the default 300 s budget. A failed proof call costs nothing but that proof: the
finding stays exactly as posted.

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
  `setsid`, `setpgid`, `setns`, `memfd_create` and `memfd_secret` fail (a memfd is under
  neither the scratch quota nor `RLIMIT_AS`). So does every call that changes **file metadata**
  (`chmod`/`fchmod`/`fchmodat`/`fchmodat2`, `chown`/`fchown`/`lchown`/`fchownat`, the `setxattr`
  and `removexattr` families, `utime`/`utimes`/`utimensat`/`futimesat`), because Landlock does not
  cover metadata; `kill()` with a negative pid (`-1` or another process group);
  `pidfd_send_signal`, `pidfd_getfd` and `rt_(tg)sigqueueinfo`; and `unshare`/`clone` with `CLONE_NEWUSER`
  (`clone3` gets `ENOSYS`, so libc falls back to `clone`, whose flags seccomp can read). Other
  syscall ABIs (i386, x32) are killed.
- **Limits**: wall clock and CPU seconds (`IDO_PROOF_TIMEOUT_SECONDS`), address space per process
  (`IDO_PROOF_MEMORY_MB`), an 8 MB stack per thread (`RLIMIT_STACK`, whatever the host's
  `ulimit -s`), files up to min(8 MB, the disk cap) (`RLIMIT_FSIZE`), 64 open
  descriptors per process (`RLIMIT_NOFILE`), 16 new processes/threads (`IDO_PROOF_MAX_PROCESSES`),
  no core dumps, `no_new_privs`. With `IDO_PROOF_CGROUP_PARENT` (preferred where available) the
  run also gets its own cgroup (`memory.max` for the whole tree, `pids.max`). The whole process
  group is killed at the deadline.
- **Disk**: at most `IDO_PROOF_DISK_MB` (64 MB) and 4096 files in the scratch dir.
  - When the worker may mount (root with `CAP_SYS_ADMIN`), the scratch dir is a **tmpfs with
    `size=IDO_PROOF_DISK_MB`**: a hard cap that also counts files held open after deletion
    (isolation layer `tmpfs-scratch-<N>mb`).
  - Otherwise a watchdog walks the scratch dir every 20 ms and, every 100 ms, adds the size of
    files the run's processes **hold open after deleting them** (from `/proc/<pid>/fd`, the run's
    process group); past the cap the run is killed (`quota_exceeded`). Worst case between two
    checks: every process holds 64 descriptors to deleted files of 8 MB each, so at most
    `8 MB x 64 x 17` (about 8.5 GB) for one 100 ms interval; in practice what the disk can write
    in 100 ms. All of it is freed when the group is killed. memfd is blocked, so anonymous files
    are not a way around the count.
  - The docker backend uses `--tmpfs` with `size=` for `/tmp` and the scratch dir.
- **Separate uid** (optional, `IDO_PROOF_JAIL_UID`): when the worker runs as root, the jail drops
  to an unprivileged uid with nothing of its own before anything else, so even a hole in the
  layers above meets ordinary Unix permissions. The Docker image ships `idoproof` (10002) for this;
  the image's default `USER ido` cannot switch users, so this needs a root worker.
- **Output cap**: stdout and stderr go to one size-capped file, never into the worker's memory.
- **Result channel**: test records go to a pipe Ido drains, handed to the runner only as an
  inherited descriptor (`IDO_PROOF_RESULT_FD`); nothing in the scratch dir is read as a result.
  Every record must carry a **per-run random nonce** that Ido sends through a second pipe
  (`IDO_PROOF_NONCE_FD`); the runner reads it and closes that pipe **before the test is
  imported** (docker: a file the runner deletes), and records without it are dropped. The pytest
  wrapper keeps the writer in a closure inside `main()` (there is no `__main__._emit` to call) and
  marks the descriptor close-on-exec. The node runner owns the `node:test` runner process (no test
  code runs there), reopens the pipe close-on-exec through `/proc/self/fd` and closes the
  inherited descriptor before spawning the test process (libuv would otherwise hand it over).
  A process that reopens the pipe through `/proc/<runner pid>/fd` can write to it, but not with
  the nonce.

`IDO_PROOF_REQUIRE_LANDLOCK=false` runs without the Landlock checks (any ABI), which keeps the
network and environment isolation but **not** the file-system isolation. Do not turn it off on a
host that holds secrets in files readable by the worker's user.

**`docker`**: a throwaway container per test: `--network none`, `--read-only` root, all
capabilities dropped, `no-new-privileges`, user `nobody`, memory / CPU / pids limits, the
repository mounted read-only, `/tmp` and the scratch dir on tmpfs of `IDO_PROOF_DISK_MB`, the
result channel a separate Ido-owned mount. Use it where the worker may run containers (not inside
the default Compose deployment, which has no docker socket and should not get one).

### gVisor: docker + runsc

There is no separate `gvisor` backend: gVisor is the docker backend with
`IDO_PROOF_SANDBOX=docker` and `IDO_PROOF_DOCKER_RUNTIME=runsc`. Every container flag above
stays exactly as it is; Ido only adds `--runtime=runsc`. How to install it: [DEPLOY.md](DEPLOY.md#9-proofs-under-gvisor-optional).

**What it adds.** With runc (and with the `jail`) the test's system calls go straight to the
host kernel; seccomp and namespaces narrow them, but one exploitable kernel bug reachable from
an allowed call is enough to leave the sandbox. Under runsc the test talks to gVisor's Sentry, a
kernel written in Go that runs in user space; the Sentry itself uses a small, seccomp-filtered
set of host calls. The test still reaches the host kernel, but only through the system calls
the Sentry makes on its behalf, filtered by the Sentry's own seccomp policy (with directfs, on by
default in current runsc, that includes opening and reading files of the container's mounts
directly, rather than through a separate gofer process). A Linux kernel bug in, say, a
file-system or socket path is then reachable only if the Sentry's filtered calls hit it, not
from any call the test chooses. `dmesg` inside the container prints gVisor's own boot lines,
which is the quick way to see it is on.

**What it does not change.**
- It is still Ido's container configuration: no network, read-only root and repository,
  `nobody`, limits. A mistake there (a writable mount, a secret in an env var) is just as open
  under gVisor.
- A bug in gVisor itself, or in the host calls it does make, is still an escape path (smaller,
  not zero). It is not a VM: same host, same docker daemon.
- Side channels (CPU timing, Spectre-class) and resource exhaustion inside the limits are not
  addressed.
- It protects the worker from the test, not the result from the PR: what the threat model
  below says about forged results applies unchanged.
- **The proof worker with a docker socket is effectively root on the host.** Anyone who can
  call the Docker API can start a privileged container with `/` mounted. runsc makes the test
  safer (it has to escape gVisor first), but the docker backend itself makes a compromise of
  the worker process worse than with the `jail`, which needs no daemon and no socket. Do not
  give the socket to any other Ido process. Reduce it with one of: a socket proxy that allows
  only the calls the worker makes (`docker run` = container create / start / attach / wait,
  `docker kill`, `docker rm`, `docker info`; everything else, above all image pulls, exec,
  volumes and privileged or host-mount options, refused); a rootless Docker daemon for the
  worker; or a dedicated worker host (or VM) with nothing else on it.

Tested: `tests/integration/test_proof_gvisor_limits.py` runs a fork bomb (must stop at
`--pids-limit`) and a write past `--ulimit fsize` (must fail with EFBIG) under `--runtime=runsc`.
It is skipped unless `docker info` lists runsc and the proof image is present locally; it has
not run yet on a host with runsc.

**Fail closed.** With `runsc` configured, the proof worker asks `docker info` before each proof
job (the answer is kept 60 s). If runsc is not listed, or docker does not answer, every finding
of the job is `skipped` with `sandbox unavailable: docker runtime 'runsc' is not installed ...`
and the worker logs it. Ido never falls back to runc; and if runsc disappears between the check
and the run, `docker run` itself refuses the unknown runtime and the run is an error, not a
result.

**Where the state shows.** Only the proof worker has docker, so only it checks: when it starts,
at every maintenance step (`IDO_PROOF_SWEEP_SECONDS`) and before each proof job. It stores the
result in Redis (`ok`, `missing` or `cannot-check`, with the time; never Docker's error text,
which stays in the worker log). `ido check-config` prints it (`proof.runtime_check = ok
(checked by the proof worker 3 min ago)`) and, unless it is `ok`, a `WARNING`; it never runs
docker (one Redis read, 1 s timeouts). The public `/readyz` does not show it. No report, one
older than 10 minutes (or two maintenance intervals, if longer), or one dated more than 60 s in
the future, reads as `not checked yet (the proof worker reports it)`.
`IDO_PROOF_DOCKER_RUNTIME` set while `IDO_PROOF_SANDBOX` is not `docker` is warned as ignored.
`ido check-config` also prints the backend and runtime (`proof.sandbox = docker, runtime runsc,
gVisor`).

**Speed.** Each run pays for starting a Sentry (container start-up is slower than runc), and
system calls and file I/O cost more, so import-heavy test runs (pytest collecting many modules)
slow down most; CPU-bound code runs at about native speed. Measure on your host before demo
traffic: the proof job budget (`IDO_PROOF_JOB_BUDGET_SECONDS`) is shared by every proof of a
review, so a slower run means fewer findings proved per review, never a slower review.

### Node version and IDO_PROOF_MEMORY_MB

`IDO_PROOF_MEMORY_MB` is an address-space limit (`RLIMIT_AS`), and V8 reserves address space
(not memory) at start-up: its heap cage and its code range. When a reservation fails, V8 stops on
purpose with SIGTRAP (exit -5) before any test runs. Measured with `node -e 0`:

| Node | V8 | smallest `RLIMIT_AS` that starts |
| --- | --- | --- |
| 22.23 (production, CI) | 12.4 | 512 MB (8 MB stacks), 640 MB (16 MB stacks) |
| 24.22 (GitHub's `ubuntu-latest` image) | 13.6 | between 1024 and 1536 MB (16 MB stacks; it asks for a 512 MB code range on top of 256 + 128 + 128 MB) |

So the default 1024 MB runs Node 22. With Node 24+ set `IDO_PROOF_MEMORY_MB=1536` or more. If
Node cannot start, the proof is `error` with "node ran out of address space (V8's reason) under
IDO_PROOF_MEMORY_MB=N: no test ran". The finding is posted as before, with no PROVEN badge and no test, and
nothing is loosened. The jail caps `RLIMIT_STACK` at 8 MB because glibc reserves one stack per
thread: a host with a 16 MB `ulimit -s` would otherwise leave each run less address space. CI pins
Node 22.23.4 (`actions/setup-node`) so the Node-in-jail tests run the version production runs.
The seccomp filter was not the cause, and it is unchanged.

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
# proofs never slow the review: posted first with the proof job held, index built once for N
# findings, a timeout / error / GitHub problem leaves the comment as posted
uv run pytest -q tests/integration/test_proof_deferred.py
# nothing stuck: own proof queue, pause, atomic claim, budget, stale head, final count (fix 7);
# the sweep of killed / never-picked-up jobs, no-retry proof client, no-worker warning,
# head re-check after the last edit (fix 8)
uv run pytest -q tests/integration/test_proof_fix7.py tests/integration/test_proof_fix8.py
# the same proof job tests on Postgres 16 (a throwaway container on localhost)
docker run -d --rm --name ido-pgtest -e POSTGRES_PASSWORD=pw -e POSTGRES_USER=ido \
  -e POSTGRES_DB=ido_test -p 127.0.0.1:55432:5432 postgres:16-alpine
until docker exec ido-pgtest pg_isready -U ido -d ido_test; do sleep 1; done
IDO_TEST_POSTGRES_URL=postgresql+psycopg://ido:pw@127.0.0.1:55432/ido_test \
  uv run pytest -q tests/integration/test_proof_*.py tests/unit/test_proof_*.py
docker stop ido-pgtest
# CI runs the same proof tests on a postgres:16 service (job "proof-postgres" in
# .github/workflows/ci.yml); the main job stays on SQLite
# fix 9: a queued row waiting its turn is never swept, larger budget / DB clock,
# compare-and-set after a sweep, paused sweep, partial index, bounded sweeps,
# inactive installations, head re-check vs the RQ timeout
uv run pytest -q tests/integration/test_proof_fix9.py
# timings: proof OFF vs ON, small repo and a ~20k-file repo (fake LLM, real sandbox)
timeout 600 uv run python scripts/proof_timing.py --files 19900 --findings 3
# the sandbox: no network, no secrets from env or /proc, read-only repo, limits
uv run pytest -q tests/unit/test_proof_sandbox.py
# the security review's findings: metadata syscalls, ABI 6, signals, vetting, control run,
# disk / process caps, user namespaces (one class per finding)
uv run pytest -q tests/unit/test_proof_hardening.py
# second round: allowlist bypasses, open-and-deleted files, memfd, forged records / nonce
uv run pytest -q tests/unit/test_proof_fix2.py
# third round: the small postable grammar (every confirmed bypass refused) and the
# containerised posted command
uv run pytest -q tests/unit/test_proof_fix3.py
# fourth round: JS code never posted (tokenizer `.of` bug fixed), re-exports resolved against the
# head tree, isolated posted pytest command, no command when the PR ships pytest / conftest
uv run pytest -q tests/unit/test_proof_fix4.py
# fifth round: names patched from another file (attribute store, importlib, setattr / patch,
# sys.modules) and class attributes bound to foreign functions are not postable
uv run pytest -q tests/unit/test_proof_fix5.py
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
| Prompt injection via the PR | what the ProofAgent writes | a test that runs a payload on a **maintainer's machine** once posted (`curl ... \| sh`, env exfiltration) while still failing on an assert | only **Python** tests in the small postable grammar, whose every imported name is a `def` / `class` defined in the PR head tree, are posted, and only with a command that runs them in an offline, read-only throwaway container in isolated mode (below), with **"Review the test before running it."**; JavaScript / TypeScript test code is never posted; any other test runs in the jail but its code is never posted |
| Test code inside the jail | everything a process can do | chmod/chown/touch files it cannot open, signal the worker or other groups, new user namespaces, fill the disk or memory, fork bombs, forge the result | seccomp metadata / signal / userns rules, Landlock ABI 6 scoping, the scratch quota, rlimits or cgroup, the Ido-owned result channel + exit-code cross-check |

**JavaScript / TypeScript test code is never posted** (decision of 6 Dec 2026, fourth round: the
tokenizer read a word after `.` as an operator, so `Array.of["con" + "structor"](...)` and
`Array.of / 2 ; ...code... ; 1 / 2` passed it). A JS / TS proof still runs in the jail and can be
`PROVEN`; the comment shows `PROVEN`, the failure output and "Test available in the Ido
dashboard." The token grammar below is kept only as an extra check for the dashboard view (API
`proof.grammar_ok` / `proof.grammar_reason`), and the `.` / `?.` bug is fixed (a word after `.` /
`?.` is a property name: it ends an operand, so `x.of[k]` is a computed member and `x.of / 2` a
division).

**What may be posted** is decided by **two layers, both required** (decision of 6 Dec 2026,
after a third review round found that pytest evaluates string `skipif` / `xfail` conditions,
that `parametrize(..., indirect=True)` unlocks the real `tmp_path` fixture, and that quoted JS
object keys were never checked: an allowlist over the full language keeps losing that race).

**Layer 1: a small grammar** (`src/ido/proof/vet.py`). A test is postable only if it fits it;
anything else is not postable (it still runs in the jail and can still be `PROVEN`).

- **Python**, over the parsed syntax tree:
  - top level: a docstring, `import pytest` (no alias), imports from the repository's own modules
    (top-level names in the snapshot root and `src/`, minus anything that shadows the standard
    library or the runner's packages; no stdlib imports at all), and **zero-argument
    `def test_*():` functions**;
  - **every imported name is resolved against the PR head tree with the AST** (nothing is
    imported to check it; `RepoIndex` in `vet.py`). A name is usable only if it is a function or
    class **defined** (`def` / `class`, at the top level, unconditionally) in that very file and
    nothing else in that file binds the name. Re-exports are refused: `from mypkg.util import run`
    where `util.py` has `from subprocess import run`, `loads` from pickle, `Path` re-exported from
    `__init__.py`, `spawn = subprocess.Popen`, a `def` rebound later or with its attributes
    assigned. A module (`import mypkg.util`, `from mypkg import util`) is usable only as
    `mypkg.util.<def or class>`, and a package hands out a submodule only when its `__init__.py`
    does not bind that name to something else. Also refused: a decorator other than
    `dataclasses.dataclass`, `functools.total_ordering` / `cache` / `lru_cache`, `typing.final` /
    `runtime_checkable`, `enum.unique`; a base class other than `object`, a builtin exception,
    `enum.*Enum` / `Flag`, `typing.NamedTuple` / `Protocol` / `Generic` / `TypedDict`, `abc.ABC` or
    another class that passes the same check (`class run(subprocess.Popen)` is refused); a
    metaclass; a module that uses `globals()`, `vars()`, `setattr`, `exec`, `eval`, `__dict__`,
    `sys.modules` or a star import; a module the import system could load from something other
    than its `.py` (a `__pycache__`, `.pyc` or extension next to it, a package dir and a `.py` of
    the same name, the same top-level name at the root and in `src/`, a symlink). Without the head
    tree nothing resolves (fail closed);
  - **aliasing from anywhere in the tree** (fifth round): every `.py` file of the head tree is
    parsed (`RepoIndex.tainted`) and a name is refused when its module, its class or the name
    itself is patched by ANY file: an attribute stored on or deleted from it
    (`import mypkg.u as m; m.f = os.system`, `from mypkg.u import C; C.run = ...`), `setattr` /
    `delattr` / `monkeypatch.setattr` / `mock.patch` / `patch.object` on it (object or dotted
    string), a module reached through `importlib.import_module` / `__import__` / `sys.modules`
    (`importlib.import_module("mypkg.u").f = ...`), a module passed around as a value
    (`register(u)`, `alias = mypkg.u`), or a namespace dunder on it (`__dict__`, `__code__`, ...).
    `exec` / `eval` / `compile`, a dynamic `import_module(name)`, `sys.modules.get(...)`,
    `__builtins__` / `__subclasses__` anywhere, an unparseable or oversized `.py` file, or more
    than 20,000 files refuse every name (fail closed). `globals()` / `vars()` in a file taint
    every module that file imports;
  - **classes**: a class body may bind only `def`s (decorated with nothing, a safe decorator
    above, `staticmethod` / `classmethod` / `property` or `@x.setter`), nested classes under
    the same rule, and literals / `enum.auto()` / `dataclasses.field(...)` with literal arguments
    or a builtin factory (`default_factory=list`). `class C: run = os.system` and
    `run = staticmethod(subprocess.run)` are refused, so neither `C.run(...)` nor
    `C().run(...)` can reach a foreign function. In the test, `C.attr` (also `mod.C.attr`,
    `C.Inner.attr`) must be a member bound once in that very class body: inherited members
    (`Child.run` with `run` defined in a base) are refused;
  - **no decorators at all**, no classes, no fixtures (no arguments), no helper or nested
    functions, no `async`, `global` / `nonlocal`, lambdas, f-strings, `:=`, `*args` / `**kwargs`;
  - statements in a test: assignment to plain names (or a subscript), augmented assignment,
    expressions, `assert`, `pass`, `if` / `else`, `for` over plain names, and
    `with pytest.raises(...) [as e]` (`e` usable only as `e.value` / `e.type`);
  - `pytest` only as `pytest.raises(...)` / `pytest.approx(...)`;
  - names read: repository imports, the test's own locals (which may not rebind a builtin),
    `len int str float bool list dict set tuple sorted sum min max abs round range isinstance
    repr`, and builtin exception classes;
  - attributes only on repository names and on local result values (calls, subscripts, chains),
    never on a literal, a builtin or `pytest`; never dunders or `_private`; never `open`, `write`,
    `format`, `format_map`, `touch`, `rename`, `replace`, `unlink`, `system`, `exec`, nor
    evaluation / lookup / frame names (`eval`, `traceback`, `tb_*`, `f_*`, `gi_*`, ...) or the
    names of risky modules (`os`, `subprocess`, `pathlib`, ..., so `mypkg.os.system` is refused)
    or file-system methods (`symlink_to`, `hardlink_to`, `chmod`, `mkdir`, `rmdir`, `write_text`,
    `write_bytes`, `read_text`, `read_bytes`, `iterdir`, ...);
  - also refused: coding cookies, a BOM, non-ASCII identifiers, strings naming a dunder.
- **JavaScript / TypeScript** (dashboard check only, never posted), with a strict tokenizer (no JS
  parser is a dependency) and a token grammar:
  - top level: only `import { a, b } from './relative'` (no `..`, no aliases, no default or
    namespace imports), `import test from 'node:test'` / `import { test, it } from 'node:test'`,
    `import assert from 'node:assert'` / `'node:assert/strict'`, and `test('name', () => ...)` /
    `it(...)` calls with exactly a plain string name and a **zero-parameter** arrow (optionally
    `async`);
  - inside: `const` / `let name = ...` (block scoped), calls, `assert.*`, `.` / `?.` member access,
    object literals with plain identifier keys, array literals, plain template literals, inner
    `() => ...` arrows;
  - every free name must be imported, declared in an enclosing block, or one of `undefined NaN
    Infinity Number String Boolean BigInt Array Math JSON Map Set Date Error TypeError RangeError
    parseInt parseFloat isNaN`;
  - refused: object and array **destructuring**, **quoted**, numeric or computed keys, computed
    member access (`x[k]`, also `x[0]`: use `.at(0)`), methods / getters in literals, arrow
    parameters, `constructor`, `prototype`, `Function`, any `__dunder`, `${...}` in templates,
    `function`, `class`, `this`, `if` / `for` / `try` blocks, `require`, `import()`, `import.meta`,
    TypeScript type syntax, decorators, and anything the tokenizer could read differently from
    node (a `/` after `)` or `}`, nested regex classes, HTML-like comments, U+2028/U+2029, a BOM,
    a hashbang).

**Layer 2: the posted command never runs the test bare.** The comment shows the test, then:

```
Review the test before running it. Save it as `test_ido_proof_f_3k7qd.py` at the repository
root, then run it in a throwaway container (no network, the repository mounted read-only):
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  -v "$PWD":/src:ro -w /src -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ido-proof-python:3.12 \
  python -I -B -c 'import sys, pytest; sys.path += ["/src", "/src/src"]; sys.exit(pytest.main([
  "-q", "-p", "no:cacheprovider", "--noconftest", "-c", "/dev/null", "-o", "addopts=",
  "--import-mode=append", "--rootdir=/src", "--confcutdir=/src", "test_ido_proof_f_3k7qd.py"]))'
```

(one line in the comment). It does what Ido's own wrapper does, not `python -m pytest` (fourth
round: `-m` puts `/src` first on `sys.path`, so a PR's `pytest.py` or `pytest/` replaced pytest,
and the PR's `pytest.ini` / `pyproject.toml` `addopts = -p plugin` still applied):

- `-I` isolated mode: no `PYTHON*` variables, no user site, the current directory is not on
  `sys.path`;
- pytest is imported **before** the repository is on the path, and `/src` and `/src/src` are
  **appended** after the standard library and site-packages (`--import-mode=append` too);
- `-c /dev/null -o addopts= --noconftest -p no:cacheprovider`: no repository pytest settings,
  plugins or `conftest.py`; plugin autoload is off.

**No command is posted at all** (`posted_command_blockers` in `runners.py`) when the head tree has,
at its root or in `src/`, a `pytest`, `_pytest`, `pluggy` (or pytest's other dependencies
`iniconfig`, `packaging`, `py`, `exceptiongroup`, `tomli`), `conftest.py`, `sitecustomize` or
`usercustomize` module, package, bytecode or extension. Then the comment shows the failure output
only and "test available in the Ido dashboard" (API `proof.command_withheld`). `pytest.ini`,
`setup.cfg` and `tests/conftest.py` do not withhold it (the command ignores them).

JavaScript / TypeScript proofs get no posted command (their code is not posted). The images come
from config:

| Variable | Default | Meaning |
|---|---|---|
| `IDO_PROOF_POSTED_IMAGE_PYTHON` | `ido-proof-python:3.12` | image in the posted Python command; it must have pytest. No public image ships pytest, so with the default the comment also shows the one-time build: `printf 'FROM python:3.12-slim\nRUN pip install --no-cache-dir pytest\n' \| docker build -t ido-proof-python:3.12 -` |
| `IDO_PROOF_POSTED_IMAGE_NODE` | `node:22-alpine` | image in the posted JavaScript / TypeScript command |

An image name that is not a plain image reference falls back to the default. The poster shows a
test only next to a command that `is_contained_command` recognises (byte for byte what
`posted_command` makes for that image and file name), so a
stored bare command or an edited one is never posted; then neither test nor command is shown.
Checked by hand on 6 Dec 2026 with both fixtures: the posted command fails on the buggy head,
passes on the fix, and inside the container a write to the repository gets `EROFS` and a
connection gets `ENETUNREACH`. The fourth-round command's Python part is checked by a unit test
(`test_the_posted_python_run_ignores_a_planted_pytest_and_its_settings`): with a planted
`pytest.py`, `json.py`, `conftest.py` and `pytest.ini` addopts, none is used, the test fails on
the bug and passes on the fix.

A test that is not postable still runs in the jail and can still be `PROVEN`; its code stays
in the database (dashboard, API `proof.test_code` with `shareable: false` and `vet_reason`) and
the comment shows only the failure output (first line of each failing test's message, in a text
fence) plus "available on request in the Ido dashboard".

**Residual risk**: the repository's own modules are importable, and a module the PR adds can do
anything when it is imported or called: a `def run_shell()` that calls `subprocess.run` is a real
definition and passes the name check, a package's `__init__.py` runs on import, a class body can
define an `__eq__` that runs anything, and default arguments are evaluated on import.
**Accepted residual (fifth round)**: dunder methods (`__init__`, `__eq__`, `__hash__`,
`__iter__`, `__enter__`, ...) and default arguments of repository classes and functions can run
any repository code when the test merely constructs, compares or calls them; a repository
function can return or receive a foreign callable or class (`def get(): return os.system`, a
function that patches a class object it is handed), and code that reaches a module through
introspection the AST scan does not model (`getattr(builtins, name)`, an instance's `__class__`)
is not seen. Ido does not try to vet what repository code does once it runs. **The posted
container (no network, read-only repository, all capabilities dropped, `no-new-privileges`,
throwaway) is the boundary.** The name check stops thin re-exports and aliasing, not repository
code that does harm itself. That is what the container is for, and why a posted test still says "Review the
test before running it." The container shares the host kernel and the maintainer's docker
daemon; it is a throwaway, offline, read-only box, not a VM.

What the control run does and does not give: on the base the code under test is the reviewed,
merged code, so "passes on the base" is not PR-controlled. On the head, the PR's own code runs
inside the test process and can still make a test fail on purpose.

**Residual risk of the result channel**: Python tests run **in the wrapper's process** (that is
how pytest works), so test or PR code there can still write to the result descriptor, walk the
garbage collector to the wrapper's closure, or read the nonce from its own memory
(`/proc/self/mem`); the nonce and the closure stop accidental and naive forgery
(`__main__._emit`, writing to a descriptor found in `/proc/self/fd`), not a determined in-process
attacker. Node test files run in a separate process that holds neither the descriptor nor the
nonce; reading the runner's memory would need ptrace-level access, which Yama
(`ptrace_scope >= 1`) refuses to a child and seccomp refuses as `ptrace` / `process_vm_readv` /
`pidfd_getfd`. In both cases the records must still agree with the runner's exit code. That can only make Ido claim a bug **in that same PR**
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
- The PR's `conftest.py` and pytest ini settings are **not** applied, neither inside the sandbox
  nor by the posted command (`--noconftest -c /dev/null`); a repository with a top-level
  `conftest.py` gets no posted command at all (see the threat model).
- The whole-tree aliasing scan is conservative: a repository whose own tests monkeypatch a
  function (`monkeypatch.setattr(mypkg.u, "f", ...)`), that loads plugins with a dynamic
  `importlib.import_module(name)`, or that has one `.py` file this Python cannot parse gets no
  posted test code for the affected names (or at all); the failure output is still shown.
- A test that imports a re-exported name (`from mypkg import Thing` where `__init__.py` re-exports
  it) is not postable even when harmless; the model is not told this yet, so such proofs show the
  failure output only.
  A test that needs a fixture from `conftest.py` errors instead of proving (and fixtures are
  outside the postable grammar anyway).
- The posted command needs Docker on the maintainer's machine, and the default Python image has
  to be built once (the comment shows the one-liner).
- Without a tmpfs (an unprivileged worker), the scratch quota is a watchdog, not a file system
  limit: a fast writer can overshoot by what it writes in one check interval (20 ms for visible
  files, 100 ms for open-and-deleted ones; worst case above) before the run is killed. A cgroup
  (`IDO_PROOF_CGROUP_PARENT`) caps memory for the whole process tree; without one, memory is
  capped per process (`RLIMIT_AS`) and by the process count.
- The postable grammar is strict on purpose: many ordinary tests (fixtures, parametrize,
  helper functions, stdlib imports, `arr[i]`, destructuring, TypeScript types) are not shown in
  the comment. They still run and can still be `PROVEN`; the ProofAgent prompt (`proof-v3`)
  asks the model to write inside the grammar.
