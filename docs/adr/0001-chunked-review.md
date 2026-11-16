# ADR 0001: Chunked review of big pull requests

Status: accepted, built on branch `ido/big-pr-review` (16 Nov 2026). Not deployed.

## Context

The spec's "Diff Ingestion Limits & Guardrails" send a PR over 1,000 changed lines or 20 files
(`IDO_FULL_REVIEW_MAX_LINES` / `_FILES`, lockfiles and vendored files not counted) to static
analysis only. On real product repositories most meaningful PRs (a feature with its tests, a
refactor, a dependency bump with code changes) are over that limit, so they got no AI review at
all. One single pass over a huge diff is not the answer either: the prompt grows past what the
models review well, cost grows with it, and one call has one output budget for every finding.

## Decision

A PR over the single-pass limit is split into **chunks** that each fit the single-pass budget, the
existing multi-agent review runs on each chunk, and the results are merged into **one** posted
review. Multi pipeline only (`IDO_PIPELINE=multi`, the default); the single pipeline is the A/B
baseline and keeps the static-only fallback.

1. **Plan** (`review/chunking.py`, pure, no I/O).
   - No AI review for lockfiles, vendored and build directories, generated files (name patterns and
     `@generated` / `DO NOT EDIT` markers), minified files (very long lines), files without a
     text diff (binaries, diffs too large for GitHub), pure renames, and `.ido.yml` excludes.
   - Risk score: source 1.0 > config 0.6 > tests 0.4 > docs 0.15; +1.0 for a security-sensitive
     path (auth, session, token, crypto, sql, migration, shell, exec, http, webhook, payment,
     admin, ...), +0.5 for security-sensitive added lines (SQL, subprocess, eval, pickle, secrets,
     `verify=False`, ...); x0.6 for deletion-only files; size is only a tie-break.
   - Groups: one per directory; a test file joins the group of the source file it tests
     (`test_x.py`, `x_test.go`, `x.test.ts`, `XTest.java`). Groups are packed in risk order, first
     fit, preferring the chunk with the longest shared directory prefix.
   - Limits: `IDO_CHUNK_LINES` (600) and `IDO_CHUNK_FILES` (15) per chunk, `IDO_MAX_REVIEW_CHUNKS`
     (8) chunks and `IDO_MAX_CHUNKED_LINES` (5,000) lines per PR. What does not fit is "deferred":
     lowest risk first, static analysis only, listed in the summary. A file larger than a chunk
     gets a chunk of its own, cut to `IDO_FULL_REVIEW_MAX_LINES` (whole hunks first) and marked
     "partly read".
   - Bounded: O(files x max chunks) plus a scan of at most 400 added lines per file; 200 files /
     30,000 lines and a 3,000-file PR (GitHub's listing limit) plan in well under a second
     (`tests/unit/test_chunking.py`).
2. **Run** (`review/chunked.py`). Each chunk gets its own context: its diff, the static results
   on its files, the surrounding-code window, and a short **PR overview** (title, every changed
   file with its part number, a one-line summary of every other part with the function names
   from the hunk headers), rendered as untrusted data, plus a trusted note saying which part this
   is and to anchor findings only on its diff. Triage and the specialists run per chunk, at most
   `IDO_CHUNK_PARALLELISM` (2) chunks at once.
3. **Merge.** One G0 gate over all drafts, against every reviewed file's full diff (G0 already
   drops same-file, same-line duplicates; chunks never share a file). Then the pipeline's own
   steps unchanged: severity threshold, static fusion, `.ido.yml` categories, incremental scope,
   learnings, repeat suppression. The G2 verifier runs per chunk (each sees its own diff) and its
   verdicts are merged. Then, among the findings the verifier kept, a cross-chunk dedupe:
   findings of different chunks with the same category and a similar title are one root cause;
   the strongest is kept and names the other places ("The same issue also appears at ...").
   The judge runs once, on the PR overview and the diff of the files that have findings. The
   comment cap, storing, the G1 head re-check and posting are the pipeline's own code: **one**
   review per PR head.
4. **Summary.** A "Large PR, reviewed in parts" block lists the AI-reviewed parts and files,
   partly read files, parts left to static analysis by the budget or an outage, deferred files,
   and the files not for AI review with their reasons.

## Cost model

Every call still goes through the `BudgetGuard` (per run, per day, per month, per installation
per day, tokens per run), so a chunked review can never cross a cap:

- **Calls in flight count.** Before a call starts, the guard holds its worst case (estimated
  prompt + the full output cap) and releases it when the real cost is recorded, so calls running
  in parallel (parts, specialists, verifiers) cannot together cross a cap.
- **Hard chunked cap.** `IDO_CHUNKED_MAX_USD_PER_PR` (default 0 = `IDO_MAX_USD_PER_RUN`, $0.50; it
  can only be lower than the per-run cap) tightens the guard's per-run cap for that job, so it
  bounds every call of the review (parts, verifiers, judge), not only part admission.
- **Retries continue the budget.** A review job is retried by RQ up to 3 times (after a crash
  or a timeout kill). The guard starts from what the job's earlier attempts already spent
  (`llm_spend` rows of the job), so the per-run cap is per job, not per attempt; and each finished
  part's spend is written and committed at once, so a timeout kill cannot hide it from the retry.
  **Bound per big PR, retries included: `min(IDO_CHUNKED_MAX_USD_PER_PR, IDO_MAX_USD_PER_RUN)`
  ($0.50 by default), and never over the day, month and installation caps.**
- **Time.** The pipeline has its own deadline: `IDO_REVIEW_DEADLINE_FRACTION` (0.7) of
  `IDO_JOB_TIMEOUT_SECONDS` (600, also the RQ job timeout), so 420 s. A part is started only when
  `IDO_CHUNK_PART_SECONDS` (120) plus `IDO_CHUNK_TAIL_SECONDS` (90, verifier + judge + posting)
  still fit before it; once the deadline has passed no verifier or judge call starts (unverified
  findings are not posted; code ranks instead of the judge) and the review is posted inside the
  remaining 30% of the job timeout. Parts not started are listed as "stopped: time budget". A
  model call already running is not interrupted (its own timeout and retries apply).

Before a chunk starts, its cost is planned: triage + every specialist the repository allows +
its verifier, each at the estimated prompt tokens and `IDO_CHUNK_EXPECTED_OUTPUT_TOKENS` (1,200)
output tokens, at the router's model prices. A chunk is admitted only when that plan, plus the
verifier reserve of every chunk already admitted, plus one judge call, plus one worst-case call
(the guard's own projection at the full output cap), fits the live headroom. Chunks are admitted
strictly in risk order: when the next chunk does not fit, the scheduler waits for running chunks
to settle their real spend and checks again; with nothing running it stops, and that chunk and
every later one keep static analysis only. A chunk whose triage picked fewer specialists shrinks
its reservation at once. So the budget is spent on the riskiest code first, verifier money is
never spent on specialists, and specialist money is never wasted on findings that cannot be
verified.

Rough numbers (Sonnet $3/$15 and Haiku $1/$5 per million tokens; a 600-line chunk is ~10k prompt
tokens): ~$0.10-0.20 per chunk with 2-4 specialists and the Sonnet verifier. At the default
$0.50 per-run cap that is 2-3 chunks (about 1,200-1,800 changed lines of the riskiest code); the
default 8-chunk, 5,000-line plan needs a per-run cap of about $1.50-2.00 (`IDO_MAX_USD_PER_RUN`).
These are estimates; the live spend per chunk is in `llm_spend` and in the
`chunked_review_completed` audit event.

## Interplay

- **Incremental re-review (PR #19):** the narrowed diff of a push is what is measured, so a small
  push to a big PR gets an ordinary single-pass review. A chunked review that read every
  reviewable file in full stores `models.incremental.truncated = false` and is a baseline for the
  next push; one that deferred, cut or skipped anything stores `true` (or `degraded = "partial"`),
  so the next push gets a full review.
- **Repeat suppression (PR #14) and learnings:** they run on the merged findings exactly as
  before; a finding still open from an earlier commit is listed, not posted again, and a copy of
  it from another place is folded into it (its earlier comment already named that place).
- **Folding after verification.** The cross-part dedupe runs on the findings that passed the G2
  verifier, so a representative that its part's verifier rejected (or could not verify) never
  takes the other parts' copies with it. This costs a little more verifier input than folding
  first; correctness wins.
- **Untrusted overview.** File paths and hunk-header names come from the PR author, so the
  overview goes through the same injection scan as the PR title and description (audited,
  flagged in the summary), and every untrusted block neutralises a `</untrusted_source>` (or an
  opening tag) inside its content, so data can never close its own block.
- **Off switches:** `IDO_CHUNKED_REVIEW=false` (server) or `chunked_review: false` (`.ido.yml`,
  can only turn it off) restore the static-only fallback; `max_review_chunks` in `.ido.yml` can
  only lower the server limit.
- Not used per chunk: repository context beyond the diff (`IDO_REPO_CONTEXT`), context v1
  related files and the MCP context layer. All three are off by default; turning them on for
  chunks is future work (each multiplies GitHub calls by the chunk count).

## Trade-offs

- A cross-file bug whose two halves land in different chunks is only seen through the overview
  (file names and function names, not code). Grouping by directory and pulling tests next to
  their source keeps the common cases together; it does not make cross-chunk bugs as visible as
  in a single pass.
- More calls per PR than a single pass (one triage and one verifier per chunk). In exchange each
  call is small enough to review well, and the budget goes to the riskiest code first.
- The cross-chunk dedupe uses titles; two genuinely different problems with near-identical
  titles in different parts would fold into one comment that names both places.
- The risk score is a heuristic on paths and added lines, not a model; it can rank a dangerous
  file with a bland name low. Static analysis still runs on every allowed file.

## What only a live run can prove

The planned-vs-real cost per chunk on real models, whether real specialists use the overview to
find cross-file issues, and precision/recall of chunked reviews on real big PRs (the benchmark
sets top out at 399 changed lines).
