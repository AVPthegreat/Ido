# Head to head on GitHub: Ido against other AI pull-request reviewers (run of 13-14 Nov 2026)

**Question.** On the same real pull requests, posted on GitHub, how do Ido's live reviews compare
with other AI code reviewers installed on the same repository?

> Names and numbers on this page come from **our own single run**, on the dates stated, with
> every tool on its default settings and free plan. They are not the vendors' published figures.
> The founder decides before any competitor is named on the website.

## What was run

- **Repository:** the public `AVPthegreat/ido-benchmark`. `main` holds the base excerpt of each of
  the 87 `real_v1` cases under `cases/<case_id>/` (licences and sources: its `NOTICE.md` and
  `licenses/`). One PR per case (`case/<case_id>` into `main`) changes the excerpt to the head
  version: for the 60 buggy cases the real code before a security-advisory fix (the fix
  reversed), for the 27 clean cases an ordinary upstream commit. Same data and labels as
  `real_world.md`.
- **PR text:** the dataset's neutral title (`Update <file>`), empty description, identical for
  every tool. PRs were opened in a fixed random order (seed 66), one every 5 minutes, from
  13 Nov 21:23 to 14 Nov 04:40 UTC, and never merged.
- **Tools found on the repository:**
  - **Ido** (`ido-review-g66`), as deployed on its live server: the multi-agent pipeline; posted
    findings are labelled `anthropic/claude-haiku-5-5`. Reviewed 87 of 87 PRs.
  - **CodeRabbit** (`coderabbitai`), free OSS plan ("Advanced", profile CHILL, defaults, no
    `.coderabbit.yaml`). The plan allows **about one review per hour** on this repository; every
    other PR got a "Review limit reached" note. It auto-reviewed 10 PRs while they were being
    opened; one more (tornado_01) was reviewed after the documented `@coderabbitai review`
    request once the opening had finished (one earlier request was itself rate limited).
    **Reviewed 11 of 87 PRs.**
  - **GitHub Copilot** (`copilot-pull-request-reviewer`) was requested automatically on every PR
    and answered every time "unable to review ... insufficient remaining quota". **0 of 87:
    not measured.**
  - **Gemini Code Assist** made no comment, review or check on any PR (nor on the setup PR). Our
    token cannot list app installations, so we cannot prove it is not installed; most likely it
    is not installed on this repository. **Not measured.**
- **Scoring:** exactly Ido's benchmark matcher (`ido.bench.metrics`, used with `src/` of this
  repository): a comment counts when it lies within 2 lines of a labelled bug location, one
  comment per bug at most. Only **inline comments anchored to a line** are scored. Review bodies
  and summary/walkthrough comments carry no line and are never scored (all tools post them). A
  comment on a removed (left-side) line is moved to the head line where that code sat (no tool
  did this here). The stricter first-line re-scoring of `real_world.md` is also reported.
  Scripts: `scripts/h2h_*.py`; data: `eval/results/h2h/comments.json`.

## Results

**The fair comparison is on the 11 PRs both tools reviewed** (9 bugs, 2 clean PRs). Which PRs
CodeRabbit got was decided by its hourly limit and the random opening order, not by us.

| tool (11 common PRs) | precision | recall | F1 | clean PRs flagged | time to first review, p50 |
|---|---|---|---|---|---|
| **Ido** | 100% (8/8) | 89% (8/9) | **0.94** | 0 of 2 | 30 s (all 87 PRs) |
| CodeRabbit | 86% (6/7) | 67% (6/9) | **0.75** | 1 of 2 | 145 s (its 11 PRs) |

![Common PRs](../../eval/results/h2h/h2h-quality-common.svg)

- Per PR: both caught 5 of the same bugs. Ido alone caught 3 (jsonpath_01, lxml_01, undici_01:
  CodeRabbit reviewed them and posted "no actionable comments"). CodeRabbit alone caught 1
  (mistune_01, where Ido posted nothing). CodeRabbit's one false alarm is a "Minor" comment on the
  clean tornado_01 PR (a header written into a reused request object); it may well be a fair
  point, but by the dataset's rule a comment on a clean PR counts as a false alarm.
- First-line scoring changes nothing for either tool here (all their comments start at or
  near the labelled lines).
- **This is a small sample.** 3 against 1 on discordant bugs is not statistically significant
  (two-sided sign test p = 0.63). The honest reading: on these 11 PRs Ido was at least as good as
  CodeRabbit, and it answered every PR about 5 times faster.

**Ido on all 87 PRs, live on GitHub:** precision 86% (44/51), recall 73% (44/60), **F1 0.79**,
4 of 27 clean PRs flagged (15%), 0.59 inline comments per PR, first review in 30 s median
(53 s max). This matches the offline real_v1 runs (multi-agent F1 0.77; single 0.76-0.81), so the
live service performs as measured offline. Recall by class: security 37/47, logic 4/7,
quality (ReDoS) 3/6.

**Coverage** (a tool that does not review a PR cannot catch its bug):

![Coverage](../../eval/results/h2h/h2h-coverage.svg)

Counting every PR, with a PR the tool did not review as all bugs missed, CodeRabbit's recall on
the free plan is 10% (6/60, F1 0.18). That is a statement about the free plan's hourly limit
during a run of 87 PRs in 7 hours, not about its review quality; do not quote it as a quality
number. Full tables (also per PR): `eval/results/h2h/results.md`.

## Cost

- Ido: paid from Ido's own server budget. We did not read the server's spend record; from the
  offline real_v1 per-review costs (multi on Haiku $0.0026, default multi $0.0132) the 87
  reviews cost an estimated **$0.25 to $1.15**. The setup PR (149 files) was over Ido's
  full-review limit, so Ido skipped its AI review at no cost.
- CodeRabbit and Copilot: $0 (free plans; no credits were bought).

## Limitations (read before quoting)

- **One run per tool, on 13-14 Nov 2026.** LLM reviewers vary between runs (Ido's offline F1
  moved by 0.03-0.04 between repeat runs).
- **Only 11 PRs for the head-to-head**, because of CodeRabbit's free-plan limit; a paid plan
  or a run spread over 4 days would cover all 87. The 95% interval on a recall over 9 bugs is
  roughly +-0.3.
- Every tool at **default settings on a free plan**; no tool was tuned. Paid tiers may behave
  differently (CodeRabbit "Pro", Copilot with quota). Copilot and Gemini could not be measured.
- The PRs are **reversed security fixes**: small, focused, often "a check was removed".
  Security advisories dominate the buggy half. Real bug-introducing PRs are larger and messier.
- **Clean means no known bug**, not bug-free: a correct comment on a clean PR is counted as a
  false alarm (this affected CodeRabbit's one false alarm).
- Each case is an **excerpt** (the changed block plus context), with no rest of the upstream
  repository, for every tool alike. Tools that index the repository (CodeRabbit) could also see
  the repo's `README.md` (which says the repository holds known-vulnerable code) and `NOTICE.md`
  (which names each case's advisory); we have no sign any tool used them, but they were visible
  to all tools equally.
- Only line-anchored comments are scored. A tool that explains a bug only in its summary gets
  no credit; we found no such case among the 11 common PRs (CodeRabbit's misses all said "no
  actionable comments").
- Tool versions are not exposed by the apps beyond what they print (Ido: multi pipeline, Haiku
  5.5 findings; Semgrep 1.180.0 static layer; CodeRabbit: "Advanced" plan, CHILL profile).

## Reproduce

1. `H2H_WORK=... python scripts/h2h_build_setup.py <bench clone>`: base excerpts, NOTICE,
   licences (licence texts fetched with `gh api repos/<repo>/license`).
2. `H2H_BENCH=<clone> H2H_WORK=... python scripts/h2h_open_prs.py`: one PR per case, paced.
3. `python scripts/h2h_coderabbit_retrigger.py <deadline> [<last review time>]`: hourly
   `@coderabbitai review` for PRs CodeRabbit skipped (run it after all PRs are open).
4. `python scripts/h2h_collect.py`, then `python scripts/h2h_score.py extract <raw dir>
   <triggers json>` and `python scripts/h2h_score.py score`.
