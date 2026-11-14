# Quality v2: why Ido missed 1 in 5 bugs, and what changed (14 Nov 2026)

**Question.** On real_v2 (407 real PRs, 7 languages) Ido caught 80% of known bugs, JavaScript was
weak (54-67%), and the multi-agent pipeline was not better than one reviewer. Why, and what fixes it
without raising the cost of a review past about $0.016?

**Method (anti-overfitting).** All diagnosis and tuning used only the **tuning split** (167 cases:
126 bugs, 41 clean). The final candidates were run **once** on the **held-out split** (240 cases:
179 bugs, 61 clean), whose labels were not read while designing. Held-out numbers are the headline.
The "before" rows are the existing real_v2 runs re-scored on exactly the same 240 held-out cases
(`scripts/improve_compare.py`). Every change is behind a setting; the old behaviour stays available.

HEADLINE_PLACEHOLDER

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


RESULTS_PLACEHOLDER
