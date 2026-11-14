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
| 13 Nov 23:16 | base-pragent | pragent (Sonnet) | 407 | 5.226 |
| 13 Nov 23:57 / 14 Nov 00:09 | **lost**: v-single-haiku, v-single-haiku-r2, v-multi-haiku were killed by the runner script's 90-minute `timeout` before writing a report (the runs were slower than planned because five ran at once). Tokens were spent but not recorded; estimate from the pilot rates and the time they ran | single Haiku x2, multi all-Haiku | ~350 each | ~1.8 (estimate) |
| 14 Nov 00:20 | judge pilot (Haiku judge, rejected) and Sonnet judge on single Sonnet | judge | 243 pairs | 0.111 |
