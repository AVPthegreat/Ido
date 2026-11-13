# Eval datasets

## bench_v1/ (the benchmark)
45 hand-built PR cases with 37 planted, labelled bugs (security / logic / quality) and 9 clean PRs,
split into `tuning` and `heldout`. Used by `ido eval run`. See `bench_v1/README.md`.

## tiny/ (smoke set)
The original 14 toy cases (Phase 3). Kept only as a fast smoke test for the old harness
(`ido eval tiny`); not a benchmark.
