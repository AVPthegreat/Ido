"""Martian Code Review Bench (offline), run on Ido and scored by Martian's own judge.

    ido martian fetch             # benchmark checkout + the 50 PRs (diffs, changed files)
    ido martian run --dry-run     # fake LLM + fake judge, 3 PRs, end to end, free
    ido martian estimate          # what a real run costs (no paid call)
    ido martian run --yes --max-usd 10   # the real run (needs IDO_MARTIAN_BENCH_ENABLED=true)
    ido martian clean             # delete every fetched file

Modules:
  dataset   pinned benchmark checkout, golden PR list, shallow per-PR fetch
  gateway   local OpenAI-compatible endpoint for Martian's scripts: fake judge
            (dry run) or a metered forwarder with a hard spend cap (real run)
  judge     builds Martian's workspace and runs their steps 2, 2.5 and 3 and
            their score_profiles.py, unmodified
  estimate  cost forecast before a real run
  run       orchestration and the report

See docs/benchmark-martian.md.
"""
