# Real-LLM spend for real_v2 (hard budget: $35)

Cost is computed from each call's recorded tokens and the list prices in `src/ido/bench/pricing.py`
(Sonnet 5.5 $2 / $10, Haiku 5.5 $0.10 / $0.50 per million tokens in / out); PR-Agent's from LiteLLM's
price map through the driver's usage hook. Every run had a `--max-usd` cap. Budget caps were raised only in
the environment of these eval commands (`IDO_MAX_USD_PER_DAY/MONTH/INSTALLATION_DAY=100`); nothing on the
production server was touched.

| finished (UTC) | run | configs | cases | USD |
|---|---|---|---|---|
| 13 Nov 21:50 | pilot (10 new cases) | static, single, multi | 10 | 0.332 |
| 13 Nov 21:54 | PR-Agent pilot | pragent | 4 | 0.054 |
| 13 Nov 22:27 | base-static | static | 407 | 0 |
| 13 Nov 23:14 | base-single | single (Sonnet) | 407 | 4.822 |
| 13 Nov 23:16 | base-pragent (4 cases crashed in PR-Agent; counted as misses) | pragent (Sonnet) | 407 | 5.176 |
| 13 Nov 23:57 / 14 Nov 00:09 | **lost**: v-single-haiku, v-single-haiku-r2, v-multi-haiku were killed by the runner script's 90-minute `timeout` before writing a report (the runs were slower than planned because five ran at once). Tokens were spent but not recorded; estimate from the pilot rates and the time they ran | single Haiku x2, multi all-Haiku | ~350 each | ~1.8 (upper estimate: ~90% of two Haiku single runs and ~60% of a multi all-Haiku run) |
| 14 Nov 01:35 | base-multi | multi (default routing) | 407 | 5.564 |
| 14 Nov 01:40 | v-single-haiku | single (Haiku) | 407 | 0.481 |
| 14 Nov 01:50 | v-single-haiku-r2 | single (Haiku), repeat | 407 | 0.505 |
| 14 Nov 02:33 | v-multi-haiku | multi, every agent on Haiku | 407 | 1.188 |
| 14 Nov 03:53 | base-multi-r2 | multi (default routing), repeat | 407 | 5.378 |
| 14 Nov 00:20-04:10 | LLM judge (`scripts/real_v2_judge.py`): a Haiku judge pilot (rejected: it said NO to clearly correct matches), a PR-Agent pass (discarded: its titles are generic categories), then Sonnet on the 7 Ido runs | judge | 1,315 verdicts kept | 0.692 |
| | **total (measured 23.5 + judge 0.7 + lost runs ~1.8 estimated)** | | | **about $26.0 of $35** |

The per-run reports are in `runs/`; `results.md`, `summary.json`, `matrix.json` and the charts are built from
them by `scripts/real_v2_analysis.py`.
