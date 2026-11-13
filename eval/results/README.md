# eval/results/

## bench/ (the benchmark)
`ido eval run` writes a dated set per run into `bench/`:
`<stamp>-<dataset>-<split>-measured|FAKE.{json,md}` plus a `-quality.svg` chart.

- `measured` = every configuration in the file is a real measurement: LLM-free configs (`static` =
  Semgrep through the pipeline, `signals` = built-in regexes) or LLM configs run with `--llm real`.
- `FAKE` = at least one configuration ran on the offline fake provider. A plumbing check,
  never a result; such files are not committed.
- `bench/latest.json` holds the newest measured summary per configuration. The dashboard reads
  it through `GET /api/eval/bench/latest`. A configuration missing there has not been measured.

## Removed
The Oct 2026 `*-tiny-simulated.*` reports (oracle reviewer, 100% by construction) were deleted on
12 Nov 2026: they measured the harness, not Ido, and read like claims.
