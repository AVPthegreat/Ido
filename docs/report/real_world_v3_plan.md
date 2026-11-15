# real_v3: plan and cost of a full run (15 Nov 2026)

**Question.** real_v2 flatters every reviewer: its buggy PRs are single reversed fixes (median 9
changed lines), its labels were narrowed by an AI agent, every configuration ran once (run-to-run
F1 moved by 0.04), and no PR was large or mixed. How do we measure Ido on PRs that look like
customers' PRs, and what does that cost?

**What is built (not yet run with a real model).**

- **Dataset `eval/datasets/real_v3/`**: 216 cases, 160 with one known bug and 56 clean, 7 languages
  (Python 39, JavaScript 31, TypeScript 21, Go 36, Java 32, PHP 23, Ruby 34), 128 permissively
  licensed projects. Every PR has 60-399 changed lines in 3-12 files (median 167 lines, 5 files;
  51 / 80 / 85 cases at 50-99 / 100-199 / 200-400 lines). A buggy PR is a slice of real upstream
  commits applied forward plus a real fix reversed; the bug lines are a median 1.4% of the
  changed lines, so commenting on every hunk no longer earns location credit. File order is a seeded
  shuffle, titles name no file, and advisory ids / fix notes are removed from what the reviewer sees.
  Licence and notice texts are stored per project (`real_v3/licenses/`). Method and limits:
  [`eval/datasets/real_v3/README.md`](../../eval/datasets/real_v3/README.md).
- **Held-out split kept**: a buggy case inherits its real_v2 split (real_v2's held-out bugs were
  never read while tuning). Tuning 84 cases (60 buggy, 24 clean), held out 132 (100 buggy, 32 clean).
- **Human-labelling kit** for 60 buggy cases (`scripts/real_v3_label_kit.py make` writes
  `real_v3/label_kit/index.html`; not committed). No case is
  human-labelled yet: all 160 bugs carry `label_source: "ai"`.
- **Repeat runs**: `ido eval run ... --repeats N` reviews every case N times per LLM
  configuration and reports, per metric and split, the mean and a 95% CI across runs (Student t;
  `ido.bench.metrics.mean_ci`). LLM-free configurations run once. `--max-usd` counts every repeat.

## Floors any reported score must beat (no model calls)

Two trivial baselines run in the bench (`--config first-file,smallest-file`, one comment at each
hunk of the chosen file, same matcher; `eval/results/real_v3/baselines.json`):

| baseline | bug file chosen | precision | recall | F1 | clean PRs flagged |
|---|---|---|---|---|---|
| smallest-change file | 61 / 160 (38%; uniform 20%) | 14% | 34% | 0.20 | 100% |
| first file | 21 / 160 (13%) | 3% | 10% | 0.04 | 100% |
| (same baselines on real_v2) | 301 / 305 | 37-38% | 92% | 0.53-0.54 | 100% |

Known limitation: the reversed fix is a small edit, so the bug's file is the smallest change more
often than chance. A reviewer's real_v3 result is only meaningful well above the smallest-file row
(and at a clean-PR rate far below 100%).

## Cost of a full run (estimate)

Measured cost per review on real_v2 (`real_world_v2.md`, `improvements.md`) scaled to real_v3's
bigger prompts (`scripts/real_v3_cost_estimate.py`, `eval/results/real_v3/cost_estimate.json`): the
offline fake provider ran the real pipeline on every case of both datasets with no model call and
measured prompt size per review: single reviewer 2,975 -> 6,698 tokens (x2.25), multi-agent 5,888
-> 17,224 (x2.93). Input cost is scaled by that ratio; output cost by x3 (more files, more
findings; a deliberate upper bound). Nothing is truncated: real_v3's largest PR (399 lines, 12
files) is inside the review budget (1,500 lines, 60 files).

| configuration | real_v2 measured USD / review | real_v3 estimate USD / review | one run (216) | 3 runs (216) | 3 runs, held out only (132) |
|---|---|---|---|---|---|
| single Sonnet (quality v2, default) | $0.0150 | $0.038 | $8.21 | $24.62 | $15.05 |
| single Haiku (quality v2, budget) | $0.0015 | $0.0042 | $0.91 | $2.72 | $1.66 |
| multi v2, all Haiku | $0.0042 | $0.0126 | $2.72 | $8.16 | $4.99 |
| multi, default routing | $0.0135 | $0.0405 | $8.75 | $26.24 | $16.04 |
| PR-Agent 0.49 `/review` (Sonnet) | $0.0128 | $0.0384 | $8.29 | $24.88 | $15.21 |
| static (Semgrep), once | $0 | $0 | $0 | $0 | $0 |

- **Everything, 3 repeats, all 216 cases: about $87.** One repeat: about $29.
- **Recommended: the three configurations that matter (single Sonnet, single Haiku, multi
  all-Haiku), 3 repeats, all 216 cases: about $36** (held out only: about $22). Add PR-Agent
  (3 repeats, about $25) only if the comparison with an open-source baseline is needed for the
  deck. The LLM judge rescoring adds well under $1 per run.
- Budget the run at the estimate plus 30% and set `--max-usd` per command to that run's share.
  Run at most 3 jobs at once (real_v2 lost three runs to a script timeout when five ran together).

Commands (from a checkout of this branch, with the bench env that holds `IDO_LLM_API_KEY`; caps
raised only for the command, as in real_v2):

    ido eval run --dataset eval/datasets/real_v3 --config single --llm real --repeats 3 \
        --max-usd 32 --results-dir eval/results/real_v3/runs/single-sonnet
    IDO_LLM_MODEL=anthropic/claude-haiku-5-5 \
      ido eval run --dataset eval/datasets/real_v3 --config single --llm real --repeats 3 \
        --max-usd 4 --results-dir eval/results/real_v3/runs/single-haiku
    IDO_LLM_MODEL_SECURITY=anthropic/claude-haiku-5-5 IDO_LLM_MODEL_VERIFIER=anthropic/claude-haiku-5-5 \
      ido eval run --dataset eval/datasets/real_v3 --config multi --llm real --repeats 3 \
        --max-usd 11 --results-dir eval/results/real_v3/runs/multi-haiku

## Pilot

The brief allowed a real-model pilot of at most 10 cases and one configuration (under $1; the
estimate above puts 10 single-Sonnet reviews at about $0.38). **It was not run**: no model key is
set in the environment this branch was built in, and the bench docs name no other key source; keys
are never read from env files by hand. **Real API spend: $0.00.** What did run (no cost): the whole
real_v3 set through the real pipeline on the offline fake provider (single and multi, 0 errors on
216 cases), and the CLI with `--repeats 2` on 10 held-out cases (report written, repeat table
present). The pilot to run first, with the key set:

    ido eval run --dataset eval/datasets/real_v3 --config single --llm real --split tuning \
        --limit 10 --max-usd 0.8 --results-dir eval/results/real_v3/pilot

It checks the cost estimate ($/review on 10 large PRs) before the full run is approved.

## What the founder or Pranjal must do (human labels)

1. We generate the page (`python scripts/real_v3_label_kit.py make`) and send
   `eval/datasets/real_v3/label_kit/index.html`; open it in a browser (works offline, phone or laptop).
2. Type a name, then for each of the 60 cases read the one-line summary (and the upstream fix link
   if unsure), tick or untick the head lines where the bug is, and pick a verdict. About 2-4 minutes
   a case, 2-4 hours in all; it can be done in sittings (answers stay in the browser).
3. Press **Download answers** and send the JSON file back. We import it
   (`scripts/real_v3_label_kit.py import`); only then do those cases become `label_source: human`.
   If both people label the same case and disagree, it stays `ai` and is listed for a talk.

## Decision needed

Approve the full run (recommended: about $36, three configurations x 3 repeats on all 216 cases),
or the held-out-only version (about $22). Until then no real-model numbers exist for real_v3.
