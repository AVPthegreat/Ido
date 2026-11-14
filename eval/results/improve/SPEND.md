# Real-LLM spend for the quality-v2 work (hard budget: $15)

Cost from each call's recorded tokens and `src/ido/bench/pricing.py` (Sonnet 5.5 $2/$10, Haiku 5.5
$0.10/$0.50 per million tokens in/out). Budget caps raised only in the eval command's environment.

| when (UTC) | run | config | cases | USD |
|---|---|---|---|---|
| 14 Nov 08:41 | **lost**: diagnostic single on the 25 tuning misses; the report writer crashed on a Decimal (fixed) | single Sonnet | 25 | ~0.30 (estimate) |
| 14 Nov 08:47 | **lost**: diagnostic multi, killed after the crash above was found | multi | ~17 of 43 | ~0.25 (estimate) |
| 14 Nov 08:48 | diag-single: base config on the 25 tuning cases single Sonnet missed (drop reasons recorded) | single Sonnet | 25 | 0.302 |
| 14 Nov 09:05 | diag-multi: base config on 43 tuning cases multi or single missed | multi | 43 | 0.529 |
| 14 Nov 09:45 | T2: v3 prompt + language policies, surrounding 25/200, gate v2 | single Sonnet | 167 (tuning) | 2.689 |
