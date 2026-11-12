# Evaluation, benchmark, MCP and PR-Agent (lane `bench`)

## What was built

1. **A labelled known-bug PR benchmark, `bench_v1`** (`eval/datasets/bench_v1/`): 45 PR cases,
   37 planted bugs (security 17, logic 14, quality 6) and 9 clean PRs, in Python, TypeScript,
   JavaScript and Go, split into a tuning set (21) and a held-out set (24). Every case is original
   code with full base and head files; ground-truth lines are resolved by the generator and checked
   to lie inside the diff. It replaces the 14 toy cases as the benchmark (they remain as a smoke
   set) and the oracle "simulated 100%" reports, which were deleted.
2. **A benchmark runner** (`src/ido/bench/`, `ido eval run`) that replays every case through the
   real pipeline code in five configurations: `static` (static-analysis-only baseline), `single`
   (one reviewer agent), `multi` (triage, six specialists, G0 gate, verifier, judge), `multi-mcp`
   (multi with MCP context) and `pragent` (PR-Agent 0.49 `/review`). It reports precision, recall,
   F1, false-positive rate, false discovery rate, line grounding, evidence grounding, p50/p95
   latency, tokens and USD per review, per split, per spec area and per agent, as JSON, Markdown
   and an SVG chart, and keeps `eval/results/bench/latest.json`, served at
   `GET /api/eval/bench/latest` for the dashboard's Benchmark view.
3. **An MCP server and client** (`src/ido/mcp/`, `docs/mcp.md`) on the official SDK (`mcp==2.3.0`):
   `get_pr_diff`, `get_file_at_ref`, `find_related_files`, `get_static_findings`,
   `get_repo_learnings`. Behind `IDO_CONTEXT_VIA_MCP` both pipelines gather the agents' context
   through it (a stdio child process per review in production). It also runs standalone for
   Claude Code / Claude Desktop (`ido mcp serve`).
4. **PR-Agent as the external baseline** (`src/ido/bench/pragent.py`,
   `eval/baselines/pr_agent/`): pinned `pr-agent==0.49.0` in its own virtualenv, driven per case
   on a throwaway git repo through PR-Agent's local git provider.

## Design decisions

- **Honest by construction.** The fake provider (`--llm fake`) never sees the ground truth: it
  echoes the static signal scanner through the real pipeline, so it checks plumbing only. Every
  fake report carries a banner and a `-FAKE` file name and never enters `latest.json`; only
  measurements (LLM-free configs or `--llm real`) do. A model without a known price yields
  "cost unknown", never $0.
- **Matching rule:** a posted comment is a true positive when it is in the bug's file within
  ±2 lines; one comment can claim one bug. A comment 3+ lines away is both a miss and a false
  positive (a wrong comment on a PR is noise).
- **FPR definition.** The spec gives a 15% target but no formula. The headline FPR is PR-level:
  the share of bug-free PRs that received any comment (FP / (FP + TN) over clean PRs). The share
  of posted comments that are wrong (false discovery, 1 − precision) is reported next to it.
- **Line grounding** = share of posted comments whose lines lie in a changed hunk (GitHub can
  anchor them and they point at code the PR touched); **evidence grounding** = share whose
  quoted evidence occurs verbatim in the diff (the spec's "GenAI Evaluation: factual consistency").
- **Per-agent attribution without touching the pipeline:** a recording wrapper around the LLM
  client notes which stage made each call and which drafts it returned; posted findings are
  matched back to the specialist that drafted them. In `multi`, "posted" means what the judge
  chose to post (from the `judge_completed` audit event), not every gate-passed finding.
- **PR-Agent decision (deviation from ADR-001, written down here):** the spec's ADR-001 says
  "build on PR-Agent for git integration". With 4 days to the deadline we did not rewire Ido's git
  plumbing onto PR-Agent: PR-Agent 0.49 pins `pydantic==2.14.2`, `litellm==1.105.1`,
  `starlette>=1.6` and `fastapi>=0.141` and runs on its own global settings object; pulling that
  into the worker would destabilise a tested pipeline (244 tests) for no reviewer-quality gain.
  Ido's own GitHub client already does HMAC webhooks, PR-file fetches with pagination and
  rate-limit backoff. PR-Agent is used where it gives the most evidence: as the **baseline** Ido is
  measured against (spec "Compare against PR-Agent, Qodo, CodeRabbit"), on the same cases, the
  same scorer, the same model. It runs in its own virtualenv behind a process boundary
  (`scripts/setup_pr_agent_baseline.sh`, `IDO_PRAGENT_PYTHON`, `IDO_PRAGENT_MODEL`).
- **MCP scope, said plainly:** the orchestrator calls the MCP tools on the agents' behalf once per
  review; agents do not run a free tool-calling loop. The diff is still fetched by the git step.

## Mapping to the spec

| spec item | where |
|---|---|
| MVP 10 / BR-010: benchmark on a known-bug PR dataset | `eval/datasets/bench_v1`, `ido eval run` |
| BRD §9 Success Metrics: precision, recall, F1 ≥ 0.75, FPR ≤ 15%, line grounding ≥ 98% | `src/ido/bench/metrics.py`, targets shown met / not met in every report |
| BRD §9: latency, cost per reviewed PR | p50/p95 ms and USD per review per config (`pricing.py`) |
| TRD Evaluation: groundedness, evidence usage | line grounding + evidence grounding |
| ML Evaluation: held-out portion; static-only baseline | `split` field, `heldout` headline; `static` config |
| Compare against PR-Agent | `pragent` config |
| Cost/rate-limit constraint 5: record latency/cost differences between alternatives | per-config latency, tokens and cost in one report |
| TRD "Agent tooling: MCP" | `src/ido/mcp`, `IDO_CONTEXT_VIA_MCP`, `docs/mcp.md` |
| UX "Benchmark / Metrics View" | `GET /api/eval/bench/latest` |

## Results so far (real output)

Measured on 12 Nov 2026, all 45 cases, no LLM (`ido eval run --config static`):

| config | precision | recall | F1 | FPR (clean PRs) | line grounding |
|---|---|---|---|---|---|
| static-only (built-in regex signals) | 80% | 11% (4/37) | 0.19 | 11% (1/9) | 100% |

Held-out: precision 100%, recall 5%; tuning: 75%, 17%. By area: security 3/17, logic 1/14,
quality 0/6. The one false positive is a bait case: the `sql-concat` regex fires on a
parameterised query's `%s` placeholder (reported to the static lane). This is the floor the LLM
configurations must beat. **No LLM configuration has a measured number yet**: no API key was
available to this lane, by rule. The fake-provider runs (all five configs, 45 cases, 0 errors)
only show that the plumbing works.

## Running the real benchmark (integrator)

```
export IDO_LLM_API_KEY=... IDO_LLM_MODEL=claude-sonnet-5-5 IDO_LLM_BASE_URL=<OpenAI-compatible endpoint>
sh scripts/setup_pr_agent_baseline.sh /tmp/pragent && export IDO_PRAGENT_PYTHON=/tmp/pragent/bin/python
export IDO_PRAGENT_MODEL=anthropic/claude-sonnet-5-5 ANTHROPIC_API_KEY=...   # PR-Agent uses LiteLLM
uv run ido eval run --config static,single,multi,multi-mcp,pragent --llm real --split all
```

**Cost estimate** (measured prompt sizes from the fake run: about 960 prompt tokens per review
for `single`, about 5,500 for `multi` with all six specialists; ×1.3 tokenizer margin; assumed
completions 400 / 2,000 tokens; PR-Agent about 2,500 in / 700 out):

| model (USD per 1M in/out) | single | multi | multi-mcp | PR-Agent | one full pass (45 cases) | 3 passes |
|---|---|---|---|---|---|---|
| Claude Sonnet 5.5 ($2 / $10) | $0.29 | $1.54 | $1.60 | $0.54 | **≈ $4** | ≈ $12 |
| Claude Opus 5.5 ($4 / $20) | $0.58 | $3.08 | $3.20 | $1.08 | ≈ $8 | ≈ $24 |
| Claude Haiku 5.5 ($0.10 / $0.50) | $0.02 | $0.08 | $0.08 | $0.03 | ≈ $0.20 | ≈ $0.60 |

That is about $0.034 per reviewed PR for `multi` on Sonnet 5.5. A prepaid balance of $15–30
covers three Sonnet passes with margin.

## Test evidence

`uv run pytest`: **244 passed** (213 before this lane; +31: `tests/integration/test_bench.py` 15,
`test_mcp.py` 12 incl. a real stdio child process, `test_mcp_pipeline.py` 4, one adapter
assertion). The PR-Agent driver test runs real PR-Agent 0.49 code with a scripted model when
`IDO_PRAGENT_PYTHON` is set (it was, for this count); without it: 243 passed, 1 skipped. A full
fake pass of all five configurations over the 45 cases finished with 0 errors. `ruff check`,
`ruff format --check` and `mypy` (82 files) are clean.

## Limitations

- No real-model numbers yet (needs the key); the targets are untested for the LLM configs.
- Planted bugs in small, self-contained files are easier than real PRs; the dataset was written
  by the project team. 45 cases give wide confidence intervals (one bug = 2.7 points of recall).
- One run per config; LLM nondeterminism is not averaged (run the command 3 times and compare).
- PR-Agent's issue lines are taken as reported; PR-Agent may describe issues without a line,
  which then cannot match.
- The agents do not call MCP tools autonomously (see above).

## Integration update (12 Nov 2026, branch `ido/integration`)

- `static` now means the real static layer: the pipeline in static-analysis-only mode (Semgrep with
  Ido's rules through placement and fusion; CodeQL when enabled). A case where Semgrep does not run is
  an error, never a silent zero. The old regex scanner is the `signals` configuration. The numbers in
  "Results so far" above were `signals` numbers; the `sql-concat` false positive they mention is fixed.
- "Posted" is now read from the `review_planned` audit event both pipelines write, so static findings
  that skip the judge are counted in `multi` too.
- `--llm real` uses the worker's per-agent routing (`build_router()`); every role's client is recorded.
- `--max-usd` (default $10) stops a real run once its recorded spend passes the limit; a model without
  a known price is charged the conservative fallback rate for this check.
- Current measured numbers: `docs/report/FINAL_REPORT.md` section 8.2 and `eval/results/bench/latest.json`.
