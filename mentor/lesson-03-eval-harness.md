# Lesson 03 — The Tiny Eval Harness (Phase 3)

Part of the mentor/ learning folder. Lessons 01–02 built a review loop and
hardened it. This one answers the question that decides whether Ido ever
gets *better*: **did my change actually improve anything?**

---

## 1. Why eval comes before "smarter agents"

Before this phase, "the reviewer missed the off-by-one" was a feeling. Now
it's a row in a table. The plan is explicit about why this phase exists:
**no prompt or pipeline change merges without a harness run** (once Level 1
exists). Feelings about prompts are unreliable; models are nondeterministic;
memory cherry-picks. A 14-case harness you actually run beats a perfect one
you don't.

The flywheel: change prompt → run `ido eval run` → recall/precision move (or
don't) → keep or revert. Every report carries the model id, prompt version,
thresholds, and a config hash — an unattributed number is worthless.

## 2. Dataset design: small, honest, per-bug

14 cases in `eval/datasets/tiny/cases/*.json`: 12 planted bugs covering the
plan's bug-type list (off-by-one, missing null check, SQL injection,
hardcoded secret, swallowed exception, missing await, deleted check, race,
N+1, path traversal) + a TS variant + a resource leak, and **2 clean cases
with zero bugs**.

The clean cases are the quiet geniuses of the dataset. Recall alone is
gameable — a reviewer that flags everything scores 100%. Precision needs
cases where the right answer is *nothing*. Any gate-passed finding on a
clean case is a false positive by definition.

Data lessons worth keeping:
- **Ground truth is anchored like GitHub anchors**: new-side line ranges
  inside changed hunks. The dataset's sanity check runs the *same* G0
  geometry against ground truth — if a case can't pass the gate's rules,
  it's a broken case, not a strict gate.
- Patches must be internally consistent (`@@` counts match real lines).
  Hand-authored diffs drift easily; we generated them programmatically
  (`scripts/gen_tiny_cases.py`) precisely so the bytes stay exact.
- The dataset is data, not code — adding a case is dropping a JSON file.

## 3. Metrics: define "caught" precisely or the numbers lie

```
association: finding ↔ bug iff same file AND |Δline_start| ≤ 2  (one-to-one,
             greedy nearest-first — one finding can't catch two bugs)
recall@±2    — fraction of bugs caught with a ±2-line anchor (headline)
recall-any   — same file within ±10 lines (diagnostic: are anchors drifting?)
precision    — associated findings / total passed findings
```

Why "per-bug, not per-PR" (the plan's phrase): a PR with 3 bugs where you
catch 1 is 33%, not 100%. PR-level scoring flatters luck.

Why ±2 and not exact: a reviewer pointing one line above the buggy line is
still a useful review comment; one 40 lines away is noise. Localization is
part of correctness, not a separate luxury.

Nondeterminism: `--runs 3` replays every case three times and the aggregate
reports **medians**. One lucky sample must not define a prompt.

## 4. The harness replays the REAL pipeline — that's the whole point

`run_eval` doesn't reimplement a mini-reviewer. It feeds each case's diff
through `FakeGitHubClient` into the same `run_pipeline` the worker runs:
same context builder, same prompt, same G0 gate, same sanitization. If a
gate change eats recall, the harness must feel it immediately — which only
happens if there's exactly one pipeline.

Same trick as `review-local`: fake the boundary (GitHub), keep the core real.
The only "cheat" available is `--llm oracle` — a keyword-signature reviewer
used to prove the machinery works. Its reports scream **SIMULATED** in the
title and exist only to validate plumbing; comparing a simulated report to a
real one is the one explicitly forbidden move.

## 5. Engineering scrapes from this build (all real)

1. **Unique constraints bite replay loops**: run 2 collided with run 1 on
   `repositories.full_name` (same case name). Per-run unique IDs fixed it.
   Any DB-backed loop must ask "what breaks on the second iteration?"
2. **The oracle taught us line math twice**: first it numbered lines over
   the whole prompt payload (wrong); then it couldn't catch a *deleted*
   check because deletions aren't new-side lines. Fix: walk patch lines with
   the hunk counter, anchor deletions at the following line — exactly how
   GitHub positions deletion comments. Your test oracle ends up teaching you
   the product's rules.
3. **Persist-or-not is a first-class flag**: eval writes `eval_runs` rows to
   the configured DB, but `--no-db` lets the harness produce reports before
   Postgres exists. Tools should degrade to their most useful mode, not
   refuse to run.

## 6. Reading a report

```
recall@±2 100% · precision 100% · FP 0        ← the headline (medians)
per-case table: bugs | caught ±2 | passed | TP | FP | tokens | ms
```

Tokens and latency are first-class columns (the plan calls latency
"first-class"), because recall+100% at 10× cost is usually a bad trade.
The paired `.json` keeps every finding snapshot — the raw material for
asking "why did we miss the race?" without re-running anything.

## 7. Hinglish summary / Hinglish mein samjho

**Eval kyun pehle?** Kyunki "lagta hai behtar ho gaya" science nahi hai.
Prompt badlo → `ido eval run` chalao → recall/precision numbers dekho. Har
report mein model, prompt version, config hash — bina attribution ke number
bekar hai.

**Dataset ka design:** 12 planted bugs (plan ki poori list) + 2 CLEAN cases.
Clean cases precision ke liye hain — jo reviewer sab kuch flag kare wo
recall toh jeet jayega, par clean case pe FP = 0 hona chahiye.

**"Caught" ki definition:** same file + ±2 lines = caught (localized). Ek
finding do bugs nahi pakad sakta (one-to-one). `--runs 3` aur median — ek
lucky run se prompt judge nahi hota.

**Real pipeline hi chalega:** harness `run_pipeline` ko hi bulata hai
(FakeGitHubClient ke through). Mini-reviewer banaya toh gate ka asar harness
mein dikhega hi nahi. `--llm oracle` sirf machinery check hai — SIMULATED
likha hota hai, baseline se compare karna mana hai.

**Report padhna:** headline = recall@±2, precision, FP (medians). Tokens aur
latency bhi metric hain — 10x cost pe 100% recall achi deal nahi hai.

## 8. Exercises

1. Weaken the reviewer prompt (delete the anchoring rules section), bump
   PROMPT_VERSION, run with a real key (or reason through what recall@±2
   vs recall-any divergence would appear).
2. Add a case for a bug type you keep seeing in real reviews. Run the sanity
   check from the dataset README before the harness run.
3. Make the oracle deliberately miss one case; verify the report shows the
   miss and the JSON snapshot explains where its finding landed instead.
4. Run `--runs 3` twice; compare medians. Any drift tells you about LLM
   nondeterminism, not your prompt.

## 9. Where to look

| Concept | File |
|---|---|
| Dataset + schema rules | `eval/datasets/tiny/README.md`, `cases/*.json` |
| Association + metrics + medians | `src/ido/eval/scoring.py` |
| Runner (real pipeline, reports, persistence) | `src/ido/eval/harness.py` |
| Simulated reviewer | `src/ido/llm/oracle.py` |
| CLI | `src/ido/cli.py` (`ido eval run`) |
| Eval tables | `src/ido/db/models.py` (EvalRun, EvalCaseResult), migration 0003 |
| Sanity check for new cases | `eval/datasets/tiny/README.md` |

Next lesson (04): Phase 4 — the multi-agent pipeline. Triage → parallel
specialists → G2 skeptical verifier → judge, and why cross-model
verification beats asking the same model to check its own homework.
