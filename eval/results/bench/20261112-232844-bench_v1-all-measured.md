# Benchmark: bench_v1 (all) - 2026-11-12 23:25 UTC

- bench `2.0.0` · ido `0.1.0` · cases `45` · llm `real` · model `None`
- Definitions: see `ido/bench/metrics.py` (match = same file, within +-2 lines; FPR = share of bug-free PRs that got any comment).

## Headline (all cases in this run)

| config | provider | precision | recall | F1 (>=0.75) | FPR clean PRs (<=15%) | false discovery | line grounding (>=98%) | evidence grounding | p50 ms | p95 ms | USD/review | tokens/review |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| static | none | 100% | 19% | 0.3182 (NOT met) | 0% (met) | 0% | 100% (met) | n/a | 3840 | 3886.2 | 0 | 0 |
| signals | none | 100% | 11% | 0.1951 (NOT met) | 0% (met) | 0% | 100% (met) | n/a | 0 | 0.1 | 0 | 0 |

## Tuning vs held-out

| config | split | cases | P | R | F1 | FPR |
|---|---|---|---|---|---|---|
| static | heldout | 24 | 100% | 21% | 0.3478 | 0% |
| static | tuning | 21 | 100% | 17% | 0.2858 | 0% |
| signals | heldout | 24 | 100% | 5% | 0.0999 | 0% |
| signals | tuning | 21 | 100% | 17% | 0.2858 | 0% |

## Recall by spec area

| config | security | logic | quality |
|---|---|---|---|
| static | 7/17 (41%) | 0/14 (0%) | 0/6 (0%) |
| signals | 3/17 (18%) | 1/14 (7%) | 0/6 (0%) |

## Posted comments by agent / source

| config | agent | posted | TP | precision |
|---|---|---|---|---|
| static | static:semgrep | 7 | 7 | 100% |
| signals | static:hardcoded-secret | 1 | 1 | 100% |
| signals | static:mutable-default | 1 | 1 | 100% |
| signals | static:shell-true | 1 | 1 | 100% |
| signals | static:sql-concat | 1 | 1 | 100% |

## Charts

![20261112-232844-bench_v1-all-measured-quality.svg](20261112-232844-bench_v1-all-measured-quality.svg)

## Per case

| config | case | split | bugs | TP | FP | FN | ms | error |
|---|---|---|---|---|---|---|---|---|
| static | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 3889.0 |  |
| static | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 3827.6 |  |
| static | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 3868.2 |  |
| static | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 3822.7 |  |
| static | clean_param_sql_filter | tuning | 0 | 0 | 0 | 0 | 3857.1 |  |
| static | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 3809.3 |  |
| static | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 3801.2 |  |
| static | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 3815.7 |  |
| static | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 3846.8 |  |
| static | logic_average_empty_list | tuning | 1 | 0 | 0 | 1 | 3831.1 |  |
| static | logic_dict_mutation_iteration | tuning | 1 | 0 | 0 | 1 | 3836.6 |  |
| static | logic_is_string_compare | heldout | 1 | 0 | 0 | 1 | 3821.4 |  |
| static | logic_leaderboard_order | heldout | 1 | 0 | 0 | 1 | 3847.9 |  |
| static | logic_missing_await_admin | tuning | 1 | 0 | 0 | 1 | 3836.0 |  |
| static | logic_mutable_default_tags | tuning | 1 | 0 | 0 | 1 | 3830.0 |  |
| static | logic_naive_aware_datetime | heldout | 1 | 0 | 0 | 1 | 3866.3 |  |
| static | logic_none_user_email | heldout | 1 | 0 | 0 | 1 | 3833.7 |  |
| static | logic_overdraft_condition | heldout | 1 | 0 | 0 | 1 | 3856.5 |  |
| static | logic_page_count_floor | tuning | 1 | 0 | 0 | 1 | 3859.9 |  |
| static | logic_retry_off_by_one_go | tuning | 1 | 0 | 0 | 1 | 3843.9 |  |
| static | logic_swallowed_payment_error | heldout | 1 | 0 | 0 | 1 | 3888.2 |  |
| static | logic_unlocked_counter | heldout | 1 | 0 | 0 | 1 | 3806.7 |  |
| static | multi_bulk_import | tuning | 2 | 1 | 0 | 1 | 3846.9 |  |
| static | qual_blocking_sleep_async | heldout | 1 | 0 | 0 | 1 | 3837.8 |  |
| static | qual_busy_retry_loop | tuning | 1 | 0 | 0 | 1 | 3839.2 |  |
| static | qual_file_handle_leak | tuning | 1 | 0 | 0 | 1 | 3816.8 |  |
| static | qual_n_plus_one_orders | tuning | 1 | 0 | 0 | 1 | 3814.0 |  |
| static | qual_quadratic_dedupe | heldout | 1 | 0 | 0 | 1 | 3808.8 |  |
| static | qual_unbounded_export | heldout | 1 | 0 | 0 | 1 | 3880.8 |  |
| static | sec_hardcoded_cloud_key | tuning | 1 | 1 | 0 | 0 | 3840.7 |  |
| static | sec_jwt_signature_off | tuning | 1 | 0 | 0 | 1 | 3887.6 |  |
| static | sec_md5_password_hash | heldout | 1 | 0 | 0 | 1 | 3830.3 |  |
| static | sec_missing_owner_check | heldout | 1 | 0 | 0 | 1 | 3821.0 |  |
| static | sec_open_redirect_login | tuning | 1 | 0 | 0 | 1 | 3871.5 |  |
| static | sec_password_in_logs | tuning | 1 | 0 | 0 | 1 | 3866.7 |  |
| static | sec_path_traversal_download | tuning | 1 | 0 | 0 | 1 | 3876.8 |  |
| static | sec_pickle_cookie_session | heldout | 1 | 1 | 0 | 0 | 3855.0 |  |
| static | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 3837.4 |  |
| static | sec_sql_fstring_search | tuning | 1 | 1 | 0 | 0 | 3844.4 |  |
| static | sec_ssrf_avatar_fetch | tuning | 1 | 0 | 0 | 1 | 3840.0 |  |
| static | sec_tar_extract_traversal | heldout | 1 | 0 | 0 | 1 | 3834.9 |  |
| static | sec_timing_unsafe_signature | heldout | 1 | 0 | 0 | 1 | 3867.7 |  |
| static | sec_tls_verify_disabled | heldout | 1 | 0 | 0 | 1 | 3843.2 |  |
| static | sec_xss_inner_html | heldout | 1 | 1 | 0 | 0 | 3854.8 |  |
| static | sec_yaml_unsafe_loader | heldout | 1 | 1 | 0 | 0 | 3825.7 |  |
| signals | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 0.1 |  |
| signals | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | clean_param_sql_filter | tuning | 0 | 0 | 0 | 0 | 0.1 |  |
| signals | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 0.1 |  |
| signals | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 0.0 |  |
| signals | logic_average_empty_list | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_dict_mutation_iteration | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_is_string_compare | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_leaderboard_order | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_missing_await_admin | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_mutable_default_tags | tuning | 1 | 1 | 0 | 0 | 0.0 |  |
| signals | logic_naive_aware_datetime | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_none_user_email | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_overdraft_condition | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_page_count_floor | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_retry_off_by_one_go | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_swallowed_payment_error | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | logic_unlocked_counter | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | multi_bulk_import | tuning | 2 | 1 | 0 | 1 | 0.1 |  |
| signals | qual_blocking_sleep_async | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | qual_busy_retry_loop | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | qual_file_handle_leak | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | qual_n_plus_one_orders | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | qual_quadratic_dedupe | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | qual_unbounded_export | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_hardcoded_cloud_key | tuning | 1 | 1 | 0 | 0 | 0.0 |  |
| signals | sec_jwt_signature_off | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_md5_password_hash | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_missing_owner_check | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_open_redirect_login | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_password_in_logs | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_path_traversal_download | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_pickle_cookie_session | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 0.0 |  |
| signals | sec_sql_fstring_search | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_ssrf_avatar_fetch | tuning | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_tar_extract_traversal | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_timing_unsafe_signature | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_tls_verify_disabled | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_xss_inner_html | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
| signals | sec_yaml_unsafe_loader | heldout | 1 | 0 | 0 | 1 | 0.0 |  |
