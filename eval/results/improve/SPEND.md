# Real-LLM spend for the quality-v2 work (hard budget: $15)

Cost from each call's recorded tokens and `src/ido/bench/pricing.py` (Sonnet 5.5 $2/$10, Haiku 5.5
$0.10/$0.50 per million tokens in/out). Budget caps raised only in the eval command's environment.

| when (UTC) | run | config | cases | USD |
|---|---|---|---|---|
| 14 Nov 08:43 | **lost**: diagnostic single on the 25 tuning misses; the report writer crashed on a Decimal (fixed) | single Sonnet | 25 | ~0.30 (estimate) |
| 14 Nov 08:45 | **lost**: diagnostic multi, killed after the crash above was found | multi | ~17 of 43 | ~0.25 (estimate) |
| 14 Nov 08:48 | diag-single: base config on the 25 tuning cases single Sonnet missed (drop reasons recorded) | single Sonnet | 25 | 0.302 |
| 14 Nov 09:03 | diag-multi: base config on 43 tuning cases multi or single missed | multi | 43 | 0.529 |
| 14 Nov 09:28 | T2: v3 prompt + language policies, surrounding 25/200, gate v2 | single Sonnet | 167 (tuning) | 2.689 |
| 14 Nov 09:53 | T3: v3 prompt (one finding per defect), surrounding 12/120, gate v2 | single Sonnet | 167 (tuning) | 2.477 |
| 14 Nov 10:02 | T3-haiku: same as T3 on Haiku | single Haiku | 167 (tuning) | 0.23324 |
| 14 Nov 10:13 | diag-multi-v2: multi policy v2 + gate v2 + surrounding 12/120 + floor 0.65 on the same 43 tuning cases | multi | 43 | 1.01907 |
| 14 Nov 10:34 | **HELDOUT** final single: v3 + gate v2 + surrounding 12/120 + floor 0.65 | single Sonnet | 240 (heldout) | 3.60142 |
| 14 Nov 11:00 | **HELDOUT** final single on Haiku (same settings) | single Haiku | 240 (heldout) | 0.36778 |
| 14 Nov 11:47 | **HELDOUT** multi policy v2, every agent on Haiku, gate v2 + surrounding 12/120 + floor 0.65 | multi Haiku | 240 (heldout) | 1.006 |
| | **total (measured 12.22 + lost runs ~0.55 estimated)** | | | **about $12.8 of $15** |

No key was printed or committed; no production setting or server was touched.
