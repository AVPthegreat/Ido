# Lesson 06 — Real Benchmarks + Context Upgrade (Phase 6)

Part of the mentor/ learning folder. The final planned phase: Ido gets a
memory (learnings), reads more than the diff (context v1), gets a second
opinion from a non-LLM (G3), and a path to public measurement (the bench
adapter + comparison tooling).

---

## 1. Learnings v0: the cheapest fix for the most annoying failure

The worst review-bot failure mode isn't a missed bug — it's the *same
false positive on every PR*, wearing down trust a comment at a time. G2
already rejects those findings; learnings v0 just **remembers**:

- **Record**: verifier REJECTED → store (repo, file, line bucket, normalized
  title fingerprint) in `learnings`.
- **Suppress**: before G2 runs, a new candidate with the same file, ≥0.6
  word-overlap, within ±8 lines is rejected with its own gate-check row
  (`learnings`) and an audited `learnings_suppressed` event.

Design choices worth defending:
- **Suppression happens before the verifier** — you don't pay an LLM call
  to re-reject something you already rejected once.
- **Suppression is visible**: the finding is still stored with
  `gate_status=rejected` and the reason names the learning. Silent
  censorship would be un-auditable and un-tunable.
- **Soft and repo-scoped**: a fingerprint is title words + file + coarse
  line bucket. It kills repeats without pretending to be a semantic memory.
  (pgvector semantic matching stays in the advanced backlog — earn it
  first.)

The DoD test replays the exact scenario: commit A's weak finding is
verifier-rejected; the same finding on commit B is suppressed pre-verifier
with "learned suppression" in its stored reason. One test, whole feature.

Bug that made this lesson real: my first audit counter counted
`gate.postable` **after** marking findings rejected — suppressed findings
vanish from `postable` by definition, so the counter was always 0. Measure
state changes against a snapshot taken before you mutate. (Classic.)

## 2. Context v1: more input, same budget discipline

v0 reviewed the diff blind. v1 (`IDO_CONTEXT_VERSION=v1`, still opt-in)
adds grep-level related-file tracing:

1. regex-extract imports from the diff's **added lines only**
2. map `a.b` → `a/b.py`, `a/b/__init__.py`
3. fetch candidates at the head ref via the contents API (404 = free skip)
4. cap at `IDO_RELATED_FILES_MAX` files, 120 lines each, and wrap every
   fetched file in its own `<untrusted_source name="related_file">` block

The discipline matters more than the feature: **bounded** candidates,
**bounded** size, **degrade-to-v0** on any fetch error, and related files
are data like everything else PR-derived — demarcated, never trusted. The
A/B (`eval-compare` of a v0 run vs a v1 run) decides when v1 becomes the
default; the config hash already changes, so the comparison is attributed.

## 3. G3: a second opinion that isn't an LLM

G3 static corroboration is a tiny built-in signal scanner (sql-concat,
hardcoded-secret, shell-true, eval-exec, except-pass, mutable-default,
auth-assert, yaml-unsafe-load) run over the changed lines **near a
finding's anchor** (±2 lines). A match adds evidence:

- a `g3_static` gate_check row (warn)
- a `Corroborated by static scan: <signals>` line in the posted comment
- the finding's evidence JSON

The rule from the plan is absolute: **a matching signal never
auto-confirms**. LLM verdicts and static signals are different kinds of
evidence; fusing them into a verdict is judge work (or later-phase
calibration), not a regex's job. Semgrep arrives when the harness shows
the signal set is the bottleneck.

## 4. The path to public numbers

- `eval/adapters/qodo_bench.py` maps PR-Review-Bench records onto harness
  `Case` objects (same metrics, same pipeline). It supports offline records
  (inline files — how we test it and how you'd build a private holdout) and
  a GitHub-backed mode for the live repos. CI never touches the network;
  a live run is a config change, not a code change.
- `ido eval-compare old.json new.json` prints the before/after table with
  both runs' attribution (model, prompt version, config hash) — deltas
  without attribution are how self-deception starts.
- Holdout discipline is process, not code: keep a private case file out of
  every tuning decision; report on it only when a phase ships.

## 5. Scrapes from this build

1. **The measure-after-mutation bug** (§1) — always snapshot before mutating.
2. **A test asserted the wrong neighborhood**: a signal 1 line from the
   anchor legitimately corroborates within ±2; the "silent" case needed a
   genuinely distant anchor. When a test fails, check the test's geometry
   before blaming the code.
3. **Two silent string-replace failures** in wiring scripts (a
   render-method mismatch assertion saved one; the other landed half a
   feature and broke tests at collection). The lesson from Phase 4 bears
   repeating: verify the edit landed *before* debugging the code.
4. **`--unidiff-zero` was Phase 5's gift**: knowing git's zero-context
   quirk made G3's line-math tests boring, which is what you want.

## 6. Hinglish summary / Hinglish mein samjho

**Learnings = sabse sasta fix:** verifier jo FP reject karta hai, use yaad
rakho (repo + file + line bucket + title fingerprint). Agli baar waisa hi
finding aaye toh verifier ke PAISE lagane se pehle suppress — audit event
+ gate_check ke saath (kabhi chupke se nahi). DoD test: commit A pe FP
reject hua, commit B pe wahi FP automatically suppress.

**Context v1:** sirf diff mat padho — changed files ke imports nikalo,
related files head pe fetch karo (max 3, 120 lines, 404 free), apne
untrusted blocks mein wrap karo. Koi bhi fetch fail ho toh v0 pe degrade —
context enrichment kabhi review fail nahi karega. v0 default hai; A/B jeeto
phir flip karo.

**G3 = LLM ke alawa doosri raay:** chhota regex signal scanner, sirf
changed lines pe, finding ke ±2 lines ke paas. Match hua toh evidence —
comment mein "Corroborated by static scan" + gate_check. Kabhi verdict nahi.

**Public numbers ka rasta:** Qodo bench adapter (offline fixture-tested,
live run = config change), `ido eval-compare` attribution table, aur
private holdout ka discipline. Ab "kya improve hua" ek table hai, ehsaas
nahi.

## 7. Exercises

1. Plant a repeat false positive: run the multi pipeline twice on new
   commits with the same weak finding; find both the `learnings_suppressed`
   audit event and the stored rejection reason.
2. Add a G3 signal for a bug class you care about; write the matching and
   the must-NOT-match test for it.
3. Set `IDO_CONTEXT_VERSION=v1` and diff the rendered user payload for a
   PR that imports a sibling module — check the related block is demarcated.
4. Build a 3-case private holdout JSON; prove a tuning run never reads it
   (it's a separate file — the discipline is yours to keep).

## 8. Where to look

| Concept | File |
|---|---|
| G3 signals + corroboration | `src/ido/verify/static.py` |
| Related-file tracing | `src/ido/review/context_v1.py` |
| Learnings record/suppress | `src/ido/verify/learnings.py` |
| Pipeline wiring (all three) | `src/ido/review/multi.py` |
| Bench adapter | `eval/adapters/qodo_bench.py` |
| Before/after table | `src/ido/eval/compare.py` (`ido eval-compare`) |
| Schema (migration 0005) | `src/ido/db/models.py` (`Learning`) |
| Tests | `tests/unit/test_phase6.py`, `tests/integration/test_multi_pipeline.py` |

**Where the project stands:** Phases 0–6 complete per the plan — the
vertical slice, hardening, eval, multi-agent, safe fixes, and now context +
learnings + a measurement path. The advanced backlog (tree-sitter symbol
graph, pgvector, G4 sandbox execution, GitLab/MCP) is deliberately NOT
built. What remains is operational: a real GitHub App + Postgres for the
live demo, and real-LLM eval runs to flip the single→multi default and
context v0→v1 on evidence.
