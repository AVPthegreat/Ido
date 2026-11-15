# Ido's one-click fix, measured (fixes_v1, 15 Nov 2026)

**Question.** When Ido flags a real bug and a person clicks Fix (`/ido fix F-XXXXX`), how often is the
proposed fix right and safe?

**Status: harness built and verified, flow bugs fixed; the paid model run has NOT been done yet.** No
`IDO_LLM_API_KEY` was available to the agent that built this, so there are no model numbers below. Nothing
in this file claims the fix model works. The command to produce the numbers is in "How to run".

## What was found before any model was called

Reading the code and feeding the projects' own fixes through the production validation chain (the
"oracle" run, free) found four real faults in the fix flow. All are fixed on this branch, with tests:

1. **Correct fixes were refused as "corrupt patch".** The worker called `.strip()` on the model's patch.
   That also strips a final blank context line (a space and a newline), so the last hunk had fewer lines
   than its header and `git apply` rejected it. A diff very often ends on a blank line: **18 of the 142
   upstream fixes (13%) were refused** for this reason alone. `normalize_patch` now removes only leading
   blank lines and trailing newlines, and restores missing trailing blank context; `git apply` still
   checks every context line, so a wrong restoration fails validation instead of applying. After the fix
   the oracle run applies **142 of 142**.
2. **"No safe fix" crashed the job silently.** The prompt tells the model to return `{"patch": ""}` when it
   cannot fix the finding safely, but `PatchOutput` required at least one character. The schema failed
   twice, the fallback `PatchOutput()` raised, the job failed with a `ValidationError` and **the developer
   got no comment at all**. The empty patch is now valid; the worker posts "Ido could not propose a fix for
   F-...: please fix it by hand. Nothing has been changed." and does not treat it as a job error.
3. **Unanchored insertions and file-level operations passed validation.** Validation and approval run
   `git apply --unidiff-zero`, which places a hunk with no context and no removed line by its line number
   alone: a miscounted guard would land at the wrong spot and pass every check. A deletion
   (`+++ /dev/null`) also passed for non-Python files, because the path check only read `+++ b/` lines.
   A new `patch_shape` check refuses new/deleted/renamed/re-moded/binary files and any hunk without a
   context or removed line.
4. **The preview overstated its checks.** It said "Validation: all 4 checks passed" even when the syntax
   check had been skipped (every non-Python file). It now says "Checks passed: ... Not checked:
   syntax_check (no syntax checker for this language)." and adds "This is a suggested fix: read it before
   approving. It was checked mechanically (it applies, it stays in one file, it is small), not tested."

Two smaller changes: the fix prompt now names the finding's lines (`location: path lines 12-14`; before,
the model was not told where the finding was and could edit another occurrence of the same pattern), and
the syntax check is now differential (it fails only when the patch breaks a file that parsed before it;
a file that never parsed proves nothing) and also covers JavaScript with `node --check` (parse only,
never executed) when node is installed. Go, Java, PHP, Ruby and TypeScript still have no syntax check in
the flow.

## Method

- **Cases.** `eval/datasets/real_v2`, **held-out split only** (headline numbers; nothing is tuned on it).
  Each buggy case is a real upstream fix reversed, so the true fix is the head excerpt -> base excerpt.
  A case is used when Ido's best configuration (single reviewer, Sonnet 5.5,
  `eval/results/real_v2/runs/base-single.json`) posted a finding on the bug by the benchmark's location
  matcher: **142 held-out cases** (Python 20, JavaScript 21, TypeScript 15, Go 22, Java 21, PHP 26,
  Ruby 17). Cases are ordered round-robin by language over a fixed hash, so a budget stop leaves a
  balanced sample.
- **The fix.** `scripts/fix_bench_v1.py` calls `ido.fixes.worker.propose_patch`, the exact function the
  worker runs (same prompt `fix-patch.md`, same model role `fix` = Sonnet 5.5 at medium effort,
  temperature 0, same validation chain), on the same file excerpt the reviewer saw.
- **Scoring.** (a) does the patch apply, and would the developer see a preview (every validation check
  passed); (b) syntax: the patched excerpt is spliced back into the full pre-fix file fetched from GitHub
  (all 142 fetched, excerpt located in all 142) and checked with `ast.parse` / `node --check`; other
  languages are skipped; (c) an LLM judge (Sonnet 5.5, fixed rubric in the script: fixes / partial /
  wrong / harmful, "harmful" wins when it applies) compares the proposed change with the upstream fix,
  seeing the bug line, the buggy code around both changes, the reference diff and the proposed diff;
  (d) changed lines, and whether the patch changes lines more than 3 lines away from the flagged lines.
- **Oracle sanity run (free, done).** Feeding the upstream fix itself through the same pipeline:
  142/142 apply and are previewed, 142/142 identical to upstream, 40 of the 41 Python/JavaScript full
  files parse after the splice (1 Python file is Python 2 and is skipped). Note for (d): **67 of 142
  upstream fixes (47%) themselves change lines more than 3 lines from the flagged lines**, so "touches
  lines outside the finding" is not by itself a fault.
  Results: `eval/results/fixes_v1/heldout-oracle.json`.

## Results

**Pending: not measured yet.** The build environment has no model key; how one is provided is the
founder's decision. Once `IDO_LLM_API_KEY` is set, run exactly the commands in "How to run" below and
fill this section from `python scripts/fix_bench_v1.py report --split heldout`.

## How to run (about $3.5, hard-capped)

```
cd <Ido checkout on branch ido/fixes-measured or main after merge>
export IDO_LLM_API_KEY=...   # set by the key holder; never committed or printed
uv run python scripts/fix_bench_v1.py prepare --split tuning
uv run python scripts/fix_bench_v1.py run --split tuning --limit 10 --max-usd 0.4   # judge check: read these 10
uv run python scripts/fix_bench_v1.py run --split heldout --max-usd 3.4
uv run python scripts/fix_bench_v1.py report --split heldout
```

Expected cost per case from the token sizes of real_v2 (reviewer calls on the same excerpts cost
$0.012): about $0.015-0.03 for the fix at medium effort plus about $0.01 for the judge. The script stops
before a case when spend plus a $0.06 reserve would pass `--max-usd`, and records exact spend from each
call's tokens at list price. Runs resume (results are written after every case; model calls are cached
under `.ido/llm-cache`).

## What the PR comment and dashboard should say (until the numbers exist)

"Suggested fix: read it before approving. Checked that it applies, stays in one file and is small; not
tested." This is now the preview wording. Do not claim fixes are correct, tested or safe to merge without
review; the marketing matrix row "fix PR via /ido fix" should say "suggested fix PR, human-approved".

## Limits

- Stored runs keep each finding's title, evidence lines, file and lines, but not the reviewer's free-text
  description or suggested fix; the evidence stands in for the description. Production gives the fix
  model both, so production may do somewhat better than this benchmark.
- The fix model sees the reviewer's excerpt (changed region plus up to 40 lines), not the whole file as in
  production; names defined elsewhere in the file are invisible to it and to the judge.
- Reversed fixes are small and focused; large mixed PRs are not tested. Labels are AI-made (see
  `real_world_v2.md`).
- No project tests were run: running fetched code safely without network was not cheap here. Syntax is
  checked only for Python and JavaScript (no Go, Java, PHP, Ruby or TypeScript toolchain on the machine).
- The judge is the same model family as the fix model; its rubric must be checked by a person reading 10
  tuning-split verdicts before the held-out numbers are quoted.

## Fixed after an independent review of this PR (with tests)

- **CRITICAL, already on main: outsiders could make Ido write to the base repository.** `/ido fix` and
  `/ido approve` accepted the PR author without any permission check. On a public repository anyone can
  open a PR from a fork, so an outsider could request and approve a fix; Ido then created a commit (parent =
  the fork's head) and an `ido/fix/*` branch in the base repository, where `on: push` workflows run with
  the repository's secrets. The fix PR's base was the fork's branch name, so a fork branch called `main`
  produced an Ido PR against the base repository's `main`. Now only repository writers (write or admin)
  may request, approve or reject a fix, and fix requests and approvals on a PR whose head is not in the
  same repository (a fork, a deleted fork, or a PR that cannot be read) are refused with a comment; nothing
  is pushed. The fix PR's base is the PR's live head branch, never a default such as `main`.
- **Hidden hunks in the preview.** `git apply` ignores text before the first `--- a/` and between file
  sections, but GitHub renders it in the preview comment, so a closing fence plus an HTML comment could
  hide a hunk from the approver while git still applied it. `patch_shape` is now a strict grammar: only
  `diff --git`, `index`, `--- a/`, `+++ b/`, `@@` headers and hunk lines inside the count the `@@`
  header declares; counts must match exactly; every hunk is anchored. The preview's code fence is longer
  than any backtick run in the patch.
- **Anchoring bypass.** An empty line after an unanchored hunk used to count as context; lines are now
  counted against the hunk header, so an empty line is context only inside that count.
- **Node timeout.** A `node --check` timeout on the patched file now fails the syntax check (the file parsed
  before); a timeout on the original skips with "timed out", not "node is not installed".
- **Failed pushes.** A GitHub error on creating the branch or opening the fix PR marks the fix failed
  instead of raising; if the PR could not be opened, the `ido/fix/*` branch Ido just created is deleted
  (only branches under the fix prefix can be deleted).
- **FX keys scoped to their PR.** `/ido approve` and `/ido reject` looked a fix key up across every
  repository; keys are public in comments, so a writer on another repository (their own fork, say) could
  reject or approve another installation's fix from there. A key now resolves only among fixes whose
  finding was reviewed on this PR (same installation, repository and PR number); otherwise "no such fix on
  this PR", with no GitHub call made.
- **Transient GitHub errors at approval are retryable.** A 5xx, 429 or network error while reading the PR,
  reading the file, pushing or opening the fix PR now leaves the preview awaiting approval ("approve
  again") instead of failing it for good; a branch created before the error is removed first.
- Not done (optional item): reading the file mode with one contents-API call. The contents API reports
  files, symlinks and submodules but not the executable bit, so it cannot tell 100644 from 100755; the
  tree walk (one call per directory level) stays.

The oracle run was repeated after these changes: still 142 of 142 upstream fixes apply and are previewed.

## Also fixed on the push side (with tests)

- **File mode kept.** `push_patch_branch` always wrote mode `100644`, so a fix to an executable script
  dropped its `+x` bit. It now reads the file's mode from the base tree (`GitHubClient.get_tree`, one call
  per directory level) and keeps it; a symlink, submodule or missing path is refused before anything is
  written, and the approval is marked failed with "fix not pushed".
- **Second approval at the same commit.** The branch name is `ido/fix/<finding>-<sha7>`, so approving a
  second preview of the same finding at the same head failed `create_ref` with a 422 and the approve call
  errored. On a 422 the branch is now created as `<name>-<FX key>`; an existing ref is never updated.
