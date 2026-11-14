# Quality v2: why Ido missed 1 in 5 bugs, and what changed (14 Nov 2026)

**Question.** On real_v2 (407 real PRs, 7 languages) Ido caught 80% of known bugs, JavaScript was
weak (54-67%), and the multi-agent pipeline was not better than one reviewer. Why, and what fixes it
without raising the cost of a review past about $0.016?

**Method (anti-overfitting).** All diagnosis and tuning used only the **tuning split** (167 cases:
126 bugs, 41 clean). The final candidates were run **once** on the **held-out split** (240 cases:
179 bugs, 61 clean), whose labels were not read while designing. Held-out numbers are the headline.
The "before" rows are the existing real_v2 runs re-scored on exactly the same 240 held-out cases
(`scripts/improve_compare.py`). Every change is behind a setting; the old behaviour stays available.

## Headline (held-out split, 240 cases never used for design)

| configuration | precision | recall | F1 | clean PRs flagged | USD / review | JS recall | TS recall |
|---|---|---|---|---|---|---|---|
| before: single Sonnet (real_v2 run) | 76.8% | 79.3% | 0.780 | 13.1% | $0.0118 | 75.0% | 83.3% |
| before: multi, default routing (2 runs) | 79.9%, 79.1% | 82.1%, 72.1% | 0.810, 0.754 | 14.8%, 9.8% | $0.0140, $0.0131 | 78.6%, 60.7% | 66.7%, 72.2% |
| before: single Haiku (2 runs) | 77.2%, 76.6% | 77.7%, 74.9% | 0.774, 0.757 | 21.3%, 18.0% | $0.0012 | 71.4%, 67.9% | 50.0%, 55.6% |
| before: multi all-Haiku | 79.4% | 73.2% | 0.762 | 16.4% | $0.0030 | 60.7% | 66.7% |
| **after: single Sonnet (quality v2)** | **85.3%** | **91.1%** | **0.881** | **11.5%** | **$0.0150** | **89.3%** | **88.9%** |
| after: single Haiku (quality v2) | 79.3% | 87.7% | 0.833 | 18.0% | $0.0015 | 78.6% | 77.8% |
| after: multi v2, all Haiku | 81.0% | 88.3% | 0.845 | 16.4% | $0.0042 | 78.6% | 72.2% |

- **Single Sonnet: F1 0.780 to 0.881** (paired bootstrap over cases: +0.101, 95% CI +0.060 to
  +0.144); it now misses **1 bug in 11** instead of 1 in 5, and 85% of its comments land on the bug
  (was 77%). Clean PRs flagged went from 13.1% to 11.5% (8 to 7 of 61). It also beats both earlier
  multi runs (+0.071 and +0.127 F1, both CIs above zero).
- **JavaScript recall 75% to 89%, TypeScript 83% to 89%** (Sonnet); Haiku's TypeScript collapse is
  fixed (50-56% to 78%).
- **Cost: $0.0150 per review** (was $0.0118), about **$0.90 per developer-month** at 60 reviews,
  inside the $1 ceiling. Input grew from about 2,300 to 4,650 tokens (longer prompt, checklists,
  surrounding code); output fell slightly. Latency p50 9.2 s (was 10.7 s).
- **Budget tier:** Haiku with quality v2 (F1 0.833, $0.0015) now beats the old Sonnet default (0.780)
  at a tenth of the cost; its false-alarm rate (18%) is no worse than before but higher than Sonnet's.
- Of the 179 held-out bugs, single Sonnet newly catches 25 and newly misses 4 compared with the old
  run.


## 1. What was wrong (tuning split only)

The bench now records, per case, every raw draft the agents produced and every stored finding that
was **not** posted, with the reason (`drafts`, `dropped` in the run JSON). Re-running the baseline on
the 25 tuning bugs single Sonnet had missed showed:

| why the bug was not posted | cases (of 20 still missed) |
|---|---|
| the reviewer **found it**, G0 rejected the quote as "hallucinated evidence" | 7 |
| the reviewer found it, G0 rejected it for confidence 0.40-0.50 (< 0.55) | 6 |
| the reviewer found it, G0 rejected the range as "outside the changed hunk" | 3 |
| the reviewer never wrote it | 5 |

So **three quarters of the misses were found and then thrown away by Ido's own filter**, not
missed by the model. Three concrete causes:

1. **A bug in the evidence check.** The check strips a copied diff marker only when a space follows
   it (`- foo`). A removed top-level line is shown glued to its marker (`-const LIMIT = 10`,
   `-function isLocaleNameSane(name) {`, `-var COOKIE_PAIR = /.../`), so quoting it verbatim was
   rejected as invented. This hit exactly the commonest real bug shape in the data: **a removed
   safeguard** (a deleted check, cap, permission or escape).
2. **Anchors across two hunks.** A defect that spans two hunks (a variable destructured in one hunk
   and used in the next) was anchored on a range covering both; G0 rejects any range not inside one
   hunk, so the real finding was dropped instead of narrowed.
3. **Under-confident on removals.** The v2 prompt says "0.9+ only if the diff alone proves the bug";
   the model rated "this deleted check protected X" at 0.4-0.5, under the 0.55 floor, even when it
   was right.

The remaining true misses need knowledge the prompt did not cue (argument injection through a
separate argv element, `javascript:` URLs inside an escaped `href`, overlapping regex quantifiers,
a value normalised after the permission check).

**Why multi was not better than single** (43 tuning cases, base multi, drop reasons recorded):
- the same G0 losses as single (glued markers, two-hunk anchors, low confidence);
- the **correctness specialist runs on Haiku** and rated real removals at 0.40-0.50, so the logic
  half of multi is weaker than one Sonnet reviewer;
- the cheap **triage skipped the security specialist on 43% of PRs** (232 of 407 in the base run),
  including removed escapes, limits and permission checks;
- the Sonnet **verifier rejected 2 real bugs** in the sample and almost nothing else, while costing
  41% of a multi review;
- the "tests" specialist mostly wrote "behaviour changed with no test change" findings (precision 63%).
The PRs are small (median 9 changed lines), so splitting the work across specialists buys little.

**Static analysis found 0 of 407** because the rules target application sinks (a request value
reaching SQL/shell/eval) and only report on added lines, while most real bugs here are deletions
or library code.

## 2. What changed (all behind settings)

| setting | old default | what the new value does |
|---|---|---|
| `IDO_GATE_POLICY=v2` | v1 | accept a removed line quoted with its glued `-` marker; clamp a range that spills outside its hunk to the overlap (a range touching no hunk is still rejected) |
| `IDO_REVIEW_PROMPT=v3` | v2 | policies: removed lines are code (a removed or narrowed safeguard with no replacement is a defect), a five-point checklist (trust boundaries, regexes, check-then-normalise order, boundaries, async/resources), calibrated confidence bands, anchoring rules for removals, one finding per defect; plus **per-language checklists** appended only for the languages in the diff (`src/ido/llm/prompts/policies/*.md`; TypeScript also gets JavaScript's) |
| `IDO_CONTEXT_SURROUNDING_LINES=N` (+ `_MAX_LINES`) | 0 | read-only head code N lines above/below each hunk (one contents call per file), numbered, capped per review; quotes from it count as evidence, anchors must stay in hunks |
| `IDO_REVIEW_MIN_CONFIDENCE` | 0.55 | v3 moves the confidence scale (0.5-0.65 now means "plausible, depends on unseen code"); 0.65 was chosen on the tuning split (below) |
| `IDO_MULTI_POLICY=v2` | v1 | specialists get the v3 addendum + language checklists; correctness and security always run on code PRs; calibrated verifier (reject only what the code contradicts; "cannot see the caller" is PLAUSIBLE) |
| `rules/library.yml` | - | five library-level Semgrep rules: nested-quantifier ReDoS (JS, Python), a value concatenated into `href`/`src`, `extractall()` without a filter, `for...in` copy without an own-property check |
| bench | - | `drafts` and `dropped` per case; `scripts/improve_compare.py` re-scores runs on the same split |

## 3. Tuning-split results (used for choices; inflated, see below)

Tuning split, 167 cases (126 bugs, 41 clean). These numbers are **optimistic**: the policies and
checklists were written after reading these exact misses, so they partly memorise them. They were
used only to choose settings; the honest test is section 4.

| run (tuning) | precision | recall | F1 | clean PRs flagged | USD / review | JS recall | TS recall |
|---|---|---|---|---|---|---|---|
| before: single Sonnet (base) | 80.2% | 80.2% | 0.802 | 4.9% | $0.0119 | 55.6% | 55.6% |
| before: single Haiku (base, 2 runs) | 77.4%, 75.0% | 70.6%, 71.4% | 0.739, 0.732 | 4.9% | $0.0011 | 50.0%, 61.1% | 11.1% |
| T2: v3 + surrounding 25/200 + gate v2, floor 0.55 | 73.2% | 97.6% | 0.837 | 19.5% | $0.0161 | 94.4% | 100% |
| T3: v3 (one finding per defect) + surrounding 12/120 + gate v2, floor 0.55 | 78.3% | 97.6% | 0.869 | 26.8% | $0.0148 | 88.9% | 100% |
| T3 Haiku, floor 0.55 | 75.8% | 94.4% | 0.841 | 26.8% | $0.0014 | 88.9% | 88.9% |

Choices made here (offline gate simulation on the recorded drafts, `scripts/improve_gate_sim.py`,
`eval/results/improve/gate-sim-*.txt`):
- **Confidence floor 0.65 with the v3 prompt.** On T3 Sonnet: floor 0.55 flags 27% of clean PRs,
  0.60 17%, **0.65 7%** at F1 0.856 (0.60: 0.870). The v3 prompt moved the model's scale: most clean-PR
  findings sit at 0.60 ("plausible"), real bugs at 0.75-0.9. Same picture on T2 and on Haiku.
- **Gate v2 is worth +5 recall points by itself**: T3 at floor 0.65, gate v1 recall 84.9% vs v2 89.7%,
  3 more false positives.
- **Surrounding window 12 lines, 120 per review** (T3) instead of 25/200 (T2): same recall, $0.0013
  cheaper, under the ceiling.
- **One finding per defect.** In T2, 27 of 37 "false positives" on buggy PRs were the same bug
  reported again at its second location (one bug can match only one comment), caused by the
  prompt's first "one finding per hunk" rule. T3 fixed it (precision 73% to 78%).
- **Multi v2** (43 tuning cases that base multi or single had missed): recall 44% to 74%, precision
  91%, but **$0.0237 per review**, 50% over the cost ceiling, because the security specialist now
  always runs on Sonnet and every prompt is longer. Not run on the held-out split at default
  routing for that reason (and budget); its all-Haiku form was.


## 4. Held-out results in detail

Recall by bug class (held-out):

| class | bugs | before Sonnet | before Haiku | after Sonnet | after Haiku |
|---|---|---|---|---|---|
| security | 86 | 85% | 84% | 95% | 93% |
| logic | 49 | 82% | 69% | 88% | 82% |
| resource | 16 | 75% | 88% | 94% | 100% |
| quality (ReDoS/perf DoS) | 12 | 42% | 67% | 67% | 67% |
| error-handling | 10 | 80% | 70% | 100% | 100% |
| concurrency | 6 | 67% | 67% | 83% | 50% |

Recall by language, clean PRs flagged in brackets (held-out):

| language | before Sonnet | after Sonnet | before Haiku | after Haiku |
|---|---|---|---|---|
| Go | 22/30 (0%) | 29/30 (0%) | 25/30 (0%) | 28/30 (0%) |
| Java | 21/23 (0%) | 22/23 (12%) | 17/23 (38%) | 21/23 (12%) |
| JavaScript | 21/28 (15%) | 25/28 (15%) | 20/28 (15%) | 22/28 (23%) |
| PHP | 26/32 (14%) | 32/32 (14%) | 28/32 (14%) | 30/32 (0%) |
| Python | 20/27 (36%) | 23/27 (18%) | 23/27 (36%) | 25/27 (36%) |
| Ruby | 17/21 (17%) | 16/21 (17%) | 17/21 (17%) | 17/21 (33%) |
| TypeScript | 15/18 (0%) | 16/18 (0%) | 9/18 (22%) | 14/18 (11%) |

**Static rules (all 407 cases, no LLM, free).** The five library-level rules fire on 2 PRs, both
real bugs (precision 100%, 0 clean PRs flagged): `servestatic_01` (tuning, the case the href rule was
written from) and `express_01` (held-out, the same bug family in another project). Recall 2 of 305:
static analysis on added lines structurally cannot see most bugs here, because a reversed fix mostly
**deletes** a guard. The rules are kept because they are precise and free, not because they move F1.
The JS SQL-injection rule was also fixed after a live false positive (a template literal passed as a
bound parameter to a prepared statement's `.run()` was reported as SQL injection; test files are now
skipped by that rule; regression fixture `tests/fixtures/static/js_sql_params`).

**Multi-agent (held-out, all agents on Haiku).** Multi policy v2 lifts multi all-Haiku from F1 0.762
to **0.845** (+0.083, 95% CI +0.042 to +0.128) with the same clean-PR rate (16.4%), at $0.0042 per
review. But it is **not better than single Haiku v2** (+0.012, CI -0.021 to +0.045) at 2.8 times the
cost, and both are below single Sonnet (0.881). Multi at default routing (Sonnet security +
verifier) was measured only on 43 tuning cases: recall on those former misses 44% to 74%, but
$0.0237 per review, over the cost ceiling; it was not run on held-out (budget). **Answer to "why is
multi not better":** on small PRs every specialist sees the same short diff, the Haiku correctness
specialist is weaker than one Sonnet reviewer, the triage skipped security on 43% of PRs, the
verifier mostly cost money, and all of it ran through the same G0 bugs. After the fixes multi
catches up with single, it does not overtake it, at several times the cost. Multi should stay for
large mixed PRs (not in this dataset), not as the default for small ones.

## 5. What did not work, or is not proven

- **The tuning numbers overstate the gain.** Tuning recall went to 97.6%; held-out to 91.1%. The
  checklists partly memorise tuning misses; the held-out gap (about 6 points) is that memorisation.
- **More false alarms from the removed-safeguard policy.** At the old floor (0.55) the v3 prompt
  flagged 20-27% of clean tuning PRs; refactors that delete a check really look like removed
  safeguards. The 0.65 floor fixes most of it, at the cost of a few real findings rated 0.6.
- **Ruby recall did not improve** (17 to 16 of 21 held out); concurrency has 6 held-out bugs, too few
  to call.
- **One finding per defect is a scoring effect as much as a product one.** A bug with two locations
  matches only one comment; repeating it costs precision. Developers probably prefer one comment
  too, but that is an assumption.
- **Run-to-run noise is about ±0.03 F1** (the two earlier multi runs differ by 0.056). Each new
  configuration ran once on held-out; the bootstrap CIs above cover case sampling, not model
  sampling.
- **Labels are AI-made and the PRs are reversed fixes** (small and focused); see
  `docs/report/real_world_v2.md`. A reversed fix often *deletes* a guard, which is exactly what
  policy 1 targets: on real PRs that add new code the gain is likely smaller.

## 6. Recommended defaults (this PR)

- `IDO_REVIEW_PROMPT=v3`, `IDO_GATE_POLICY=v2`, `IDO_CONTEXT_SURROUNDING_LINES=12`,
  `IDO_CONTEXT_SURROUNDING_MAX_LINES=120`; confidence floor left unset (0.65 with the calibrated
  prompts, 0.55 with the old ones; `IDO_REVIEW_MIN_CONFIDENCE` still overrides). These are now the
  code defaults.
- `IDO_MULTI_POLICY=v2` is also the new default (held-out, Haiku routing: F1 0.762 to 0.845, clean PRs
  flagged unchanged). At default routing it costs about $0.024 per review: above the ceiling.
- **Recommended pipeline: single reviewer on Sonnet** (`IDO_PIPELINE=single`). The code default
  (`multi`) and the server's `.env` were not changed here; switching the server is the operator's
  call. Haiku with the same settings is the budget tier.

## 7. Files

- Runs: `eval/results/improve/runs/` (tuning: `t2-*`, `t3-*`, `diag-*`; held-out: `heldout-*`);
  spend: `eval/results/improve/SPEND.md`; gate simulations: `eval/results/improve/gate-sim-*.txt`;
  tables: `eval/results/improve/results.md`.
- Scripts: `scripts/improve_compare.py` (same-case tables), `scripts/improve_bootstrap.py` (paired
  F1 CI), `scripts/improve_gate_sim.py` (offline G0 replay on recorded drafts).
- Code: `src/ido/verify/gate.py`, `src/ido/verify/evidence.py` (gate v2), `src/ido/review/surrounding.py`,
  `src/ido/llm/prompts/reviewer_v3.md`, `src/ido/llm/prompts/policies/`, `src/ido/llm/policies.py`,
  `src/ido/llm/prompts/specialist_addendum_v3.md`, `src/ido/llm/prompts/verifier_v2.md`,
  `src/ido/review/triage.py`, `src/ido/static_analysis/rules/library.yml`; tests
  `tests/unit/test_quality_v2.py`, `tests/integration/test_static_tools.py` (fixture `lib_patterns`).

