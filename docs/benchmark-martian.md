# Martian Code Review Bench (offline) on Ido

Status (6 Dec 2026): harness done, dry run works end to end. **The real run has
not happened yet**: it needs the paid keys below. No Ido score exists yet.

## What this measures, and what to compare it with

[Martian's Code Review Bench](https://github.com/withmartian/code-review-benchmark)
(MIT) has an offline set: 50 PRs from 5 repos (Sentry/Python, Grafana/Go,
Keycloak/Java, Discourse/Ruby, Cal.com/TypeScript) and 173 human-checked
"golden comments". An LLM judge decides, for each golden comment, whether a
tool's comment describes the same issue. Precision, recall and F-beta come out
of Martian's own scoring code.

`ido martian` reviews those 50 PRs with Ido's real pipeline and then scores
the result with **Martian's own code, unmodified**, at a pinned commit
(`23a35d0d64f7`, 20 Nov 2026):

| Martian step | file (theirs) | what it does |
|---|---|---|
| 2 | `code_review_benchmark/step2_extract_comments.py` | LLM extracts each issue from the tool's comments |
| 2.5 | `code_review_benchmark/step2_5_dedup_candidates.py` | LLM groups duplicates (a duplicate is not a false positive) |
| 3 | `code_review_benchmark/step3_judge_comments.py` | LLM judge: candidate vs golden, gives TP/FP/FN per PR |
| score | `analysis/score_profiles.py` (`score_tools`) | strict / core / all profiles, F1 and F-beta |

**Which numbers to compare with.** The numbers in the demo plan (Cubic 64.9%,
Copilot 60.9%, Greptile 60.8%, CodeRabbit 51.2%) are from Martian's *online*
leaderboard. That one is built from real public PRs and cannot be rerun offline.
The fair comparison is the **offline** table. Martian publishes every tool's
offline evaluations for three judge models, and our report puts Ido in that
same table: same PRs, same judge, same scoring code. Offline numbers that
Martian published (judge Claude Opus 4.5, profile `core`, F1):

| tool | precision | recall | F1 |
|---|---|---|---|
| qodo-extended-v2 | 67.1% | 64.6% | 65.8% |
| cubic-v2 | 61.5% | 65.8% | 63.6% |
| augment | 59.5% | 65.2% | 62.2% |
| greptile-v4-1 | 50.9% | 51.3% | 51.1% |
| copilot-v2 | 38.5% | 66.5% | 48.7% |
| coderabbit | 32.6% | 59.5% | 42.2% |

(Produced by running their `score_profiles.py --model anthropic_claude-opus-4-5-20251101 --beta 1`
on their published files. Other judges give somewhat lower numbers: Cubic gets
58.5% with Sonnet 4.5 and 58.7% with GPT-5.2.)

## How it works

```
ido martian run
  1. fetch     benchmark repo at the pinned commit (depth 1, sparse: offline/ only, .git removed)
               per PR: GitHub API (head/base SHA, changed files + patches) and a throw-away
               partial clone (--depth 1 --filter=blob:none) of just those 2 commits. Only the
               changed files' blobs are read (git ls-tree -l, then cat-file blob; submodules,
               binaries and files over 400 KB are skipped). The clone is deleted right away.
  2. estimate  every PR is reviewed once with the fake LLM (free) to measure real prompt sizes,
               which are then priced with the per-agent models (see "Cost")
  3. review    Ido's real pipeline (multi by default) with a fake GitHub that records the
               review Ido WOULD post. That review (the summary body plus each inline comment)
               is exactly what Martian's step 1 collects from GitHub for every other tool.
  4. judge     a fresh workspace laid out like Martian's offline/, with their published files
               for the chosen judge. Their steps 2, 2.5 and 3 run with --tool ido, so only
               Ido's entries are created; other tools are never re-judged or billed.
               MARTIAN_BASE_URL points at a local gateway (127.0.0.1, random port, random
               secret) that:
                 dry run   answers with a fake judge (word overlap; no network)
                 real run  forwards to the real provider under a HARD spend cap
  5. report    eval/results/martian/<stamp>-{dry,real}/martian.{json,md} + logs/ (their stdout)
```

Their scripts get a minimal environment: PATH, HOME, locale, and the
`MARTIAN_*` variables. No `IDO_*` setting and no provider key reach them. The
real judge key lives only in the gateway process.

Martian's Python dependencies come from their `uv.lock` (`uv sync --frozen`).
They are installed in `.martian-bench/judge-venv` (about 160 MB), never in
Ido's environment.

## Commands

All from the repo root, with `uv` on PATH (or pass `--uv /path/to/uv`).

```bash
# 1. Dry run: fake LLM + fake judge, 3 PRs (one each from sentry, grafana and keycloak). Free.
uv run ido martian run --dry-run

# Optional: same, but with the other tools' published rows in the table
uv run ido martian run --dry-run --judge-model anthropic/claude-opus-4-5-20251101

# 2. Fetch all 50 PRs and print the cost estimate (free, no paid call)
uv run ido martian estimate

# 3. THE REAL RUN (paid; estimate $5.90-$13.54 for 50 PRs, see "Cost")
export IDO_MARTIAN_BENCH_ENABLED=true          # feature flag, off by default
export IDO_LLM_API_KEY=...                     # Ido's reviewers: the same settings as the worker
export IDO_MARTIAN_JUDGE_API_KEY=...           # judge: a Martian API key (their default endpoint)
uv run ido martian run --max-usd 15            # prints the estimate and stops
uv run ido martian run --max-usd 15 --yes      # runs

# Judge through Anthropic's OpenAI-compatible endpoint instead of Martian's router.
# The Martian model name is kept, so the published comparison rows still match.
IDO_MARTIAN_JUDGE_API_KEY=<anthropic key> uv run ido martian run --max-usd 15 --yes \
  --judge-base-url https://api.anthropic.com/v1 \
  --judge-upstream-model claude-opus-4-5-20251101

# 4. Delete everything fetched or generated (benchmark checkout, cases, judge venv, workspaces)
uv run ido martian clean
```

Useful flags: `--limit N` (first N PRs, rotating across the 5 repos), `--pr URL`
(repeatable), `--pipeline single`, `--judge-model` (also picks which published
results directory supplies the comparison rows), `--judge-price IN,OUT` (USD per
million tokens), `--data-dir`, `--results-dir`.

## Cost and the hard spend cap

- **Estimate first.** Without `--yes`, a real run prints the estimate and exits.
  If the HIGH estimate is above `--max-usd`, the run refuses to start.
- **One budget covers both sides.** Before each PR, Ido's spend so far plus the
  per-PR high estimate plus the judge's high estimate must fit within
  `--max-usd`. If it does not, the run stops before that PR. The judge's
  gateway then gets `max_usd - review spend` as a hard cap. A request is
  admitted only if spend so far, plus what in-flight requests may cost, plus
  this request's worst case (prompt x 1.3 and 2,048 output tokens) all stay
  under the cap. A refused request gets HTTP 402, and the harness stops
  Martian's step at once. The report shows the run as incomplete.
- A model without a known price is charged at Ido's conservative unknown rate
  ($10 / $50 per million tokens), never at $0.
- Default judge price: $5 / $25 per million tokens (Claude Opus 4.5 list price;
  check it against your provider's price and set `--judge-price` if it differs).

Estimate for all 50 PRs (`ido martian estimate`, 6 Dec 2026, default per-agent
routing, Opus 4.5 judge at $5/$25):

```
Ido review pipeline   $2.00 - $5.99
Martian judge         $3.90 - $7.55  (865-1730 judge calls)
TOTAL                 $5.90 - $13.54
```

The high bound is deliberately pessimistic. It assumes 3x the measured prompt
tokens (all six specialists instead of two) and 10 Ido comments per PR. Ido's
comment budget usually posts fewer, so the expected cost is near the low end.
The plan said "under $10", but **`--max-usd 10` refuses to start**, because the
high bound is above it. Use `--max-usd 15`. The cap is hard, so the run can
never spend more than that. To stay under $10 instead, run in two halves with
`--limit` / `--pr`, or pick a cheaper judge that has published results
(`--judge-model anthropic/claude-sonnet-4-5-20250929 --judge-price 3,15`).
That judge gives different absolute numbers, so compare Ido only with that
judge's rows.

## Disk

Benchmark checkout about 56 MB, judge venv about 160 MB, cases a few MB, plus
about 12 MB per run workspace (their published files for one judge). Everything
lives under `.martian-bench/` (gitignored). `ido martian clean` removes it.
Reports go to `eval/results/martian/`.

## Honest limits

- **Training leakage.** These PRs are public and well known; models may have
  seen them. Martian says so for every tool.
- **Base contents.** Ido gets full file contents at the head SHA and at the
  PR's `base.sha`. GitHub's patch is relative to the merge base, so for an old
  PR the base text can differ slightly. It is used only for context; the diff
  itself is GitHub's.
- **Install Semgrep for the real run.** Without it, Ido's summary says
  "Semgrep could not complete". Martian's extractor may count that line as an
  issue, which is a false positive. This happens in the dry run (the fake
  extractor takes every chunk). Production has Semgrep.
- **The summary is judged too.** Same as for every other tool. A duplicate of
  an inline comment is grouped by step 2.5 and is not penalised.
- Claude Opus 4.5, the default judge, is deprecated and retires 22 Jan 2027.
  After that, use `--judge-model openai/gpt-5.2` or the Sonnet 4.5 judge. Both
  have published results.
- The dry run's numbers mean nothing. Every dry-run report says so.

## Code

`src/ido/bench/martian/` (`dataset`, `gateway`, `judge`, `estimate`, `run`),
CLI in `src/ido/cli_martian.py`. Tests: `tests/unit/test_martian_bench.py` and
`tests/integration/test_martian_bench.py`. They build a miniature
Martian-shaped tree and use no network.
