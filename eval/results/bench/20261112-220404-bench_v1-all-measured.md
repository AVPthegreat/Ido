# Benchmark: bench_v1 (all) - 2026-11-12 22:04 UTC

- bench `2.0.0` · ido `0.1.0` · cases `45` · llm `real` · model `None`
- Definitions: see `ido/bench/metrics.py` (match = same file, within +-2 lines; FPR = share of bug-free PRs that got any comment).

## Headline (all cases in this run)

| config | provider | precision | recall | F1 (>=0.75) | FPR clean PRs (<=15%) | false discovery | line grounding (>=98%) | evidence grounding | p50 ms | p95 ms | USD/review | tokens/review |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| static | none | 80% | 11% | 0.1905 (NOT met) | 11% (met) | 20% | 100% (met) | n/a | 0 | 0.1 | 0 | 0 |

## Tuning vs held-out

| config | split | cases | P | R | F1 | FPR |
|---|---|---|---|---|---|---|
| static | heldout | 24 | 100% | 5% | 0.0999 | 0% |
| static | tuning | 21 | 75% | 17% | 0.2728 | 25% |

## Recall by spec area

| config | security | logic | quality |
|---|---|---|---|
| static | 3/17 (18%) | 1/14 (7%) | 0/6 (0%) |

## Posted comments by agent / source

| config | agent | posted | TP | precision |
|---|---|---|---|---|
| static | static:hardcoded-secret | 1 | 1 | 100% |
| static | static:mutable-default | 1 | 1 | 100% |
| static | static:shell-true | 1 | 1 | 100% |
| static | static:sql-concat | 2 | 1 | 50% |

## Charts

![20261112-220404-bench_v1-all-measured-quality.svg](20261112-220404-bench_v1-all-measured-quality.svg)

## Per case

| config | case | split | bugs | TP | FP | FN | ms | error |
|---|---|---|---|---|---|---|---|---|
| static | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 0.1 |  |
| static | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| static | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| static | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 0.0 |  |
| static | clean_param_sql_filter | tuning | 0 | 0 | 1 | 0 | 0.0 |  |
| static | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| static | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 0.1 |  |
| static | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| static | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 0.0 |  |
| static | logic_average_empty_list | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_dict_mutation_iteration | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_is_string_compare | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_leaderboard_order | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_missing_await_admin | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_mutable_default_tags | tuning | 1 | 1 | 0 | 0 | 0.0 |  |
| static | logic_naive_aware_datetime | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_none_user_email | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_overdraft_condition | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_page_count_floor | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_retry_off_by_one_go | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_swallowed_payment_error | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | logic_unlocked_counter | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | multi_bulk_import | tuning | 2 | 1 | 0 | 1 | 0.1 |  |
| static | qual_blocking_sleep_async | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | qual_busy_retry_loop | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | qual_file_handle_leak | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | qual_n_plus_one_orders | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | qual_quadratic_dedupe | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | qual_unbounded_export | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_hardcoded_cloud_key | tuning | 1 | 1 | 0 | 0 | 0.0 |  |
| static | sec_jwt_signature_off | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_md5_password_hash | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_missing_owner_check | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_open_redirect_login | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_password_in_logs | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_path_traversal_download | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_pickle_cookie_session | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 0.0 |  |
| static | sec_sql_fstring_search | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_ssrf_avatar_fetch | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_tar_extract_traversal | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_timing_unsafe_signature | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_tls_verify_disabled | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_xss_inner_html | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| static | sec_yaml_unsafe_loader | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
