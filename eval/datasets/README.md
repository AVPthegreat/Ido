# Eval datasets

## bench_v1/ (the benchmark)
45 hand-built PR cases with 37 planted, labelled bugs (security / logic / quality) and 9 clean PRs,
split into `tuning` and `heldout`. Used by `ido eval run`. See `bench_v1/README.md`.

## moneyguard/ and moneyguard_holdout/ (money and data-loss guard)
55 + 10 small labelled one-file cases (payment webhooks, double charges, float money, refunds,
money endpoints without auth, destructive migrations), written for Ido, no copied code.
`uv run python -m ido.moneyguard.eval [--dataset ...]` reports recall and false-alarm rate.
The main set was labelled with the rules in view (regression set); the holdout was written after
the rules were frozen. See `docs/moneyguard.md`.

## tiny/ (smoke set)
The original 14 toy cases (Phase 3). Kept only as a fast smoke test for the old harness
(`ido eval tiny`); not a benchmark.

## real_v3/ (large mixed real-world PRs)
216 cases (160 buggy, 56 clean), 7 languages, 60-399 changed lines across 3-12 files (median 167):
a real bug (a reversed advisory or bug-fix commit from real_v2) inside a slice of real upstream
commits. Buggy cases keep their real_v2 split. Labels are AI-read until the human-labelling kit
(`real_v3/label_kit/`) is filled. See `real_v3/README.md` and `docs/report/real_world_v3_plan.md`.
