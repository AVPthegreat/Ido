# Mentor Notes — Ido Learning Folder

This folder is your personal classroom. **Every time code is written or changed,
a lesson is added here explaining it** — the what, the why, and the how, in
**English and Hinglish**, like a mentor teaching a student. Nothing is "too
obvious" to explain.

## How it works

| Thing | Rule |
|---|---|
| One lesson per task | `lesson-NN-<topic>.md` (NN increments) |
| Starts with a changelog | exact files created/modified in that task |
| Bilingual | every concept: precise English first, then Hinglish mentor-voice |
| Includes mistakes | real errors hit during the task and what they taught us |
| Ends with homework | small experiments to run yourself |

## Index

| # | Lesson | Covers |
|---|---|---|
| 00 | [Phase 0 — The Skeleton](lesson-00-phase-0-skeleton.md) | pyproject, config, logging, FastAPI app, healthz/readyz, SQLAlchemy, Alembic, RQ worker, HMAC webhook verify, Docker, CI, tests |
| 01 | [Phase 1 — The Vertical Slice](lesson-01-vertical-slice.md) | webhook endpoint, GitHub client, first review job, finding schema, gate G0 |
| 02 | [Phase 2 — Trust & Robustness Hardening](lesson-02-trust-hardening.md) | prompt-injection wrapping, comment sanitising, staleness re-anchoring, audit |
| 03 | [Phase 3 — The Tiny Eval Harness](lesson-03-eval-harness.md) | eval cases, scoring within ±2 lines, reports |
| 04 | [Phase 4 — The Multi-Agent Pipeline](lesson-04-multi-agent-pipeline.md) | triage, specialists, G2 verifier, judge |
| 05 | [Phase 5 — The Safe One-Click Fix Workflow](lesson-05-safe-fixes.md) | `/ido fix`, preview, `git apply` validation, fix PRs |
| 06 | [Phase 6 — Benchmarks + Context Upgrade](lesson-06-benchmarks-context.md) | context v1, G3 corroboration, learnings v0 |

The lessons stop at Phase 6 (October 2026). What the November lanes added (LiteLLM routing,
cost caps, Semgrep/CodeQL, human resolution, dashboard, bench_v1, MCP) is explained in plain
words in [`docs/VIVA_PREP.md`](../docs/VIVA_PREP.md).
