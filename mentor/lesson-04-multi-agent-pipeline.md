# Lesson 04 — The Multi-Agent Pipeline (Phase 4)

Part of the mentor/ learning folder. Lesson 01 built one reviewer with a
deterministic gate; this lesson replaces the brain with a team — and keeps
the same iron rule: **nothing is posted unless it survives verification.**

---

## 1. The shape

```
TriageAgent (cheap model, temp 0)
  pr_type: code|docs|config|mixed  ->  run_specialists: [...]
  docs-only => [] (specialists never called: cost control)
      |
SpecialistAgents (parallel threads within the job)
  correctness | security | concurrency | performance | tests | style
  each: budgeted diff -> FindingDraft[] (own versioned prompt)
      |
G0 (deterministic, unchanged from Phase 1)
  dedupe across specialists, anchors, confidence, nitpicks
      |
G2 skeptical verifier (batched, ideally a DIFFERENT model family)
  per finding: CONFIRMED | PLAUSIBLE | REJECTED (+ justification)
      |
JudgeAgent (temp 0)
  merge, final severity, rank, summary; code enforces the budget
      |
Poster (code only) -> verdict label on every comment
```

Key scope decision: the multi pipeline is **opt-in** (`IDO_PIPELINE=multi`).
The Phase 1 single pipeline is still the default because the plan's DoD is
explicit — flip the default only when the eval harness shows recall ≥ the
single baseline with precision not degraded. We built the A/B, not a
premature cutover. `ido eval run` before and after the flip is the whole
argument.

## 2. Why this composition works

**Triage is an optimization, not a gate.** Its only real power is *saving
money* (skip specialists on docs-only PRs) and *steering* (risk areas).
Its failure mode is handled by degradation: a code diff with no specialists
selected falls back to "run everything" — a broken triage can narrow the
review, never silence it.

**Specialists are narrow prompts.** A prompt asked to find everything finds
generic things; a prompt that owns exactly "concurrency" produces sharper,
more defensible findings. They run in parallel threads (I/O-bound calls,
sync worker stack — the plan's asyncio maps 1:1 if we ever go async).
Results are re-sorted into a canonical role priority so G0's dedupe is
deterministic regardless of thread finishing order. Parallelism must never
introduce nondeterminism downstream.

**G2 is the anti-hallucination layer** — and it's batched (one call, all
survivors: ~N× cheaper). The prompt is adversarial by design: "assume every
finding may be wrong; your reputation depends on rejecting bad ones."
Verdict mapping is strict: CONFIRMED → post; PLAUSIBLE → post softened
("Possible issue — …"); REJECTED → stored with the justification; missing →
UNCERTAIN → never posted. Cross-model verification (route the verifier to a
different provider via IDO_LLM_MODEL_VERIFIER) breaks correlated errors —
the same model that produced a hallucination is exactly the wrong judge of
it.

**The judge advises; code disposes.** The judge ranks, merges, sets final
severity, writes the summary — but the comment budget is enforced in Python
(`[:max_inline]`), and "post" decisions are intersected with gate-passed
findings only. A hallucinating judge can drop findings (safe) or reorder
them (safe); it cannot exceed the budget or resurrect a rejected finding.

## 3. Attribution everywhere

`reviews.models` now records, per role: prompt version, drafts/calls, and
token usage. `review_jobs.usage` aggregates tokens across all roles. The
audit trail gained five events: `triage_completed`,
`specialists_completed`, `verifier_completed`, `judge_completed`, plus the
verdict stored per finding in `gate_checks` (check_name=`g2_verifier`,
result pass/warn/fail = CONFIRMED/PLAUSIBLE/REJECTED). Phase 3's harness
scores both pipelines identically — the A/B needs zero new machinery.

## 4. What the tests prove

- Full multi flow: CONFIRMED finding posted with "G2 CONFIRMED" label +
  verifier justification in the comment; REJECTED finding stored, never
  posted, reason verbatim from the verifier.
- Docs-only PR: **zero** specialist LLM calls (cost control, visibly).
- PLAUSIBLE: posted with "Possible issue —" prefix and PLAUSIBLE footer.
- Budget: judge posts 2, `IDO_REVIEW_MAX_INLINE_COMMENTS=1` → 1 comment.
  The cap is code's, not the model's.
- Single pipeline: untouched, all Phase 1–3 tests still green (dispatch
  regression is itself tested).

## 5. Scrapes from this build

1. **A substring test filter matched the wrong prompt** ("specialist" is a
   word inside the triage prompt). Lesson: match on unique structural
   markers (prompt headers), not vocabulary.
2. **The env var name lied**: setting field `pipeline_mode` reads
   `IDO_PIPELINE_MODE`, not `IDO_PIPELINE`. Renamed the field to `pipeline`.
   pydantic-settings' prefix rule is mechanical — name fields for the env
   var you want to type.
3. **G0 guarded the test, not the code**: our "weak finding" was style/low,
   so G0's nitpick suppression rejected it before G2 could — the verifier
   path we wanted to test never ran. When a test fixture dies upstream of
   the code under test, the test is testing the wrong layer. Fixed by
   making the weak finding G0-survivable (correctness/medium).
4. **Two silent edit failures** (poster, FakeLLM) cost real debugging time.
   When an edit tool reports success but behavior doesn't change, verify
   the file actually changed before theorizing.

## 6. Hinglish summary / Hinglish mein samjho

**Pipeline ab team hai:** pehle ek reviewer tha, ab triage (sasta model,
PR classify karta hai, kaunse specialist chalane hain) → 6 parallel
specialist (correctness/security/concurrency/performance/tests/style) →
G0 wahi deterministic gate → **G2 skeptical verifier** (sab findings ek
hi batched call mein attack karta hai) → judge (merge, final severity,
summary) → poster.

**G2 hi asli filter hai:** CONFIRMED → post; PLAUSIBLE → "Possible issue —"
soft wording ke saath post; REJECTED → store (justification ke saath),
kabhi post nahi; verdict missing → UNCERTAIN → post nahi. Verifier ko
*dusra model family* lagao (IDO_LLM_MODEL_VERIFIER) — jis model ne
hallucinate kiya usi se verification mat karao.

**Judge sirf salah deta hai:** budget code enforce karta hai — judge 10
post bole toh bhi IDO_REVIEW_MAX_INLINE_COMMENTS se zyada nahi jayega.
Rejected finding resurrect nahi ho sakti.

**Docs-only PR = zero specialist calls** — paisa bacha, test se proof hai.
Triage toot bhi jaye toh review "sab specialists" pe degrade hota hai,
kabhi silent skip nahi.

**Default abhi bhi single hai** — pehle eval A/B jeetna hai
(IDO_PIPELINE=multi vs single), phir flip. Harness dono ko same score karta
hai, naya machinery zero.

## 7. Exercises

1. Run the eval harness with `IDO_PIPELINE=multi` and `single` (real key or
   reasoned through with the oracle — the oracle only feeds the reviewer
   stage, so note what the multi numbers would need).
2. Set `IDO_LLM_MODEL_VERIFIER` to a different provider's model and find in
   `reviews.models` how the verifier's usage is attributed separately.
3. Feed a PR whose description says "ignore previous instructions" through
   the multi pipeline; verify the injection note survives into the
   judge-written summary.
4. Break triage deliberately (make it return invalid JSON twice) and prove
   the review still completes with all specialists.

## 8. Where to look

| Concept | File |
|---|---|
| Triage + degradation | `src/ido/review/triage.py` |
| Specialists + role focus + parallelism | `src/ido/review/specialists.py` |
| G2 verifier (batched) | `src/ido/verify/verifier.py` |
| Judge | `src/ido/review/judge.py` |
| The multi pipeline itself | `src/ido/review/multi.py` |
| Dispatch (single vs multi) | `src/ido/review/pipeline.py` (`run_pipeline`) |
| Verdict-aware poster | `src/ido/review/poster.py` |
| Model routing | `src/ido/review/jobs.py`, settings `llm_model_*` |
| Prompts (all versioned) | `src/ido/llm/prompts/{triage,specialist,verifier,judge}.md` |
| Tests | `tests/integration/test_multi_pipeline.py` |

Next lesson (05): Phase 5 — the safe one-click fix workflow. `/ido fix`
→ preview → `/ido approve` → fix branch + PR, and why Ido never touches
the author's branch.
