# Real-LLM spend for the real-world benchmark (budget: $50; the coordinator's later cap: $10)

Cost is computed from each call's recorded tokens and the list prices in `src/ido/bench/pricing.py`
(Sonnet 5.5 $2 / $10, Haiku 5.5 $0.10 / $0.50 per million tokens in / out). PR-Agent's cost comes
from LiteLLM's price map, read by the driver's usage hook. Every run had a `--max-usd` cap.

| finished (UTC) | run | configs | cases | USD |
|---|---|---|---|---|
| 2026-11-13 19:54 | pilot | static, single, multi | 5 | 0.100 |
| 2026-11-13 20:00 | PR-Agent pilot (usage hook was broken, cost not recorded; estimate) | pragent | 3 | ~0.035 |
| 2026-11-13 20:05 | PR-Agent pilot after the usage fix | pragent | 2 | 0.022 |
| 2026-11-13 20:04 | base-static | static | 87 | 0 |
| 2026-11-13 20:12 | base-single | single (Sonnet) | 87 | 0.880 |
| 2026-11-13 20:15 | base-pragent (3 cases crashed before any cost was recorded) | pragent (Sonnet) | 87 | 1.027 |
| 2026-11-13 20:19 | v-single-haiku | single (Haiku) | 87 | 0.088 |
| 2026-11-13 20:25 | base-multi | multi (default routing) | 87 | 1.146 |
| 2026-11-13 20:28 | v-multi-haikusec | multi, security on Haiku | 87 | 0.583 |
| 2026-11-13 20:30 | v-multi-haiku | multi, all Haiku | 87 | 0.223 |
| 2026-11-13 20:34 | base-single-r2 | single (Sonnet), repeat | 87 | 0.909 |
| 2026-11-13 20:37 | v-single-haiku-r2 | single (Haiku), repeat | 87 | 0.089 |
| | **total** | | | **about $5.10** |

The per-run reports are in `runs/`; `results.md` and `summary.json` are built from them.
