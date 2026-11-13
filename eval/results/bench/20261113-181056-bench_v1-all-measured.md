# Benchmark: bench_v1 (all) - 2026-11-13 17:48 UTC

- bench `2.0.0` · ido `0.1.0` · cases `45` · llm `real` · model `anthropic/claude-haiku-5-5, anthropic/claude-sonnet-5-5`
- Definitions: see `ido/bench/metrics.py` (match = same file, within +-2 lines; FPR = share of bug-free PRs that got any comment).

## Headline (all cases in this run)

| config | provider | precision | recall | F1 (>=0.75) | FPR clean PRs (<=15%) | false discovery | line grounding (>=98%) | evidence grounding | p50 ms | p95 ms | USD/review | tokens/review |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| static | none | 100% | 19% | 0.3182 (NOT met) | 0% (met) | 0% | 100% (met) | n/a | 4186.7 | 8205.2 | 0 | 0 |
| single | real | 100% | 97% | 0.9863 (met) | 0% (met) | 0% | 100% (met) | 94% | 8536.8 | 11096.2 | 0.0087 | 2389 |
| multi | real | 90% | 100% | 0.9487 (met) | 0% (met) | 10% | 100% (met) | 88% | 16531.5 | 22177.7 | 0.01101 | 9066 |

## Tuning vs held-out

| config | split | cases | P | R | F1 | FPR |
|---|---|---|---|---|---|---|
| static | heldout | 24 | 100% | 21% | 0.3478 | 0% |
| static | tuning | 21 | 100% | 17% | 0.2858 | 0% |
| single | heldout | 24 | 100% | 100% | 1 | 0% |
| single | tuning | 21 | 100% | 94% | 0.9714 | 0% |
| multi | heldout | 24 | 90% | 100% | 0.95 | 0% |
| multi | tuning | 21 | 90% | 100% | 0.9474 | 0% |

## Recall by spec area

| config | security | logic | quality |
|---|---|---|---|
| static | 7/17 (41%) | 0/14 (0%) | 0/6 (0%) |
| single | 17/17 (100%) | 13/14 (93%) | 6/6 (100%) |
| multi | 17/17 (100%) | 14/14 (100%) | 6/6 (100%) |

## Posted comments by agent / source

| config | agent | posted | TP | precision |
|---|---|---|---|---|
| static | static:semgrep | 7 | 7 | 100% |
| single | reviewer | 29 | 29 | 100% |
| single | static:semgrep | 7 | 7 | 100% |
| multi | specialist:concurrency | 1 | 1 | 100% |
| multi | specialist:correctness | 19 | 17 | 89% |
| multi | specialist:performance | 3 | 3 | 100% |
| multi | specialist:security | 10 | 10 | 100% |
| multi | specialist:tests | 1 | 0 | 0% |
| multi | static:semgrep | 7 | 6 | 86% |

## Charts

![20261113-181056-bench_v1-all-measured-quality.svg](20261113-181056-bench_v1-all-measured-quality.svg)

## Per case

| config | case | split | bugs | TP | FP | FN | ms | error |
|---|---|---|---|---|---|---|---|---|
| static | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 4077.4 |  |
| static | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 4025.1 |  |
| static | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 3993.0 |  |
| static | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 4093.4 |  |
| static | clean_param_sql_filter | tuning | 0 | 0 | 0 | 0 | 4097.4 |  |
| static | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 4138.1 |  |
| static | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 4067.9 |  |
| static | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 4018.0 |  |
| static | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 4561.4 |  |
| static | logic_average_empty_list | tuning | 1 | 0 | 0 | 1 | 4186.7 |  |
| static | logic_dict_mutation_iteration | tuning | 1 | 0 | 0 | 1 | 4167.2 |  |
| static | logic_is_string_compare | heldout | 1 | 0 | 0 | 1 | 4177.6 |  |
| static | logic_leaderboard_order | heldout | 1 | 0 | 0 | 1 | 4148.4 |  |
| static | logic_missing_await_admin | tuning | 1 | 0 | 0 | 1 | 4148.1 |  |
| static | logic_mutable_default_tags | tuning | 1 | 0 | 0 | 1 | 4019.5 |  |
| static | logic_naive_aware_datetime | heldout | 1 | 0 | 0 | 1 | 4036.6 |  |
| static | logic_none_user_email | heldout | 1 | 0 | 0 | 1 | 4054.9 |  |
| static | logic_overdraft_condition | heldout | 1 | 0 | 0 | 1 | 4063.8 |  |
| static | logic_page_count_floor | tuning | 1 | 0 | 0 | 1 | 4107.3 |  |
| static | logic_retry_off_by_one_go | tuning | 1 | 0 | 0 | 1 | 4152.8 |  |
| static | logic_swallowed_payment_error | heldout | 1 | 0 | 0 | 1 | 4188.5 |  |
| static | logic_unlocked_counter | heldout | 1 | 0 | 0 | 1 | 5004.2 |  |
| static | multi_bulk_import | tuning | 2 | 1 | 0 | 1 | 6022.8 |  |
| static | qual_blocking_sleep_async | heldout | 1 | 0 | 0 | 1 | 6054.1 |  |
| static | qual_busy_retry_loop | tuning | 1 | 0 | 0 | 1 | 5527.3 |  |
| static | qual_file_handle_leak | tuning | 1 | 0 | 0 | 1 | 5818.5 |  |
| static | qual_n_plus_one_orders | tuning | 1 | 0 | 0 | 1 | 5701.4 |  |
| static | qual_quadratic_dedupe | heldout | 1 | 0 | 0 | 1 | 5943.0 |  |
| static | qual_unbounded_export | heldout | 1 | 0 | 0 | 1 | 5812.7 |  |
| static | sec_hardcoded_cloud_key | tuning | 1 | 1 | 0 | 0 | 5409.0 |  |
| static | sec_jwt_signature_off | tuning | 1 | 0 | 0 | 1 | 10514.0 |  |
| static | sec_md5_password_hash | heldout | 1 | 0 | 0 | 1 | 9272.4 |  |
| static | sec_missing_owner_check | heldout | 1 | 0 | 0 | 1 | 7517.8 |  |
| static | sec_open_redirect_login | tuning | 1 | 0 | 0 | 1 | 5670.6 |  |
| static | sec_password_in_logs | tuning | 1 | 0 | 0 | 1 | 8377.0 |  |
| static | sec_path_traversal_download | tuning | 1 | 0 | 0 | 1 | 6625.3 |  |
| static | sec_pickle_cookie_session | heldout | 1 | 1 | 0 | 0 | 6577.2 |  |
| static | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 6194.0 |  |
| static | sec_sql_fstring_search | tuning | 1 | 1 | 0 | 0 | 6229.0 |  |
| static | sec_ssrf_avatar_fetch | tuning | 1 | 0 | 0 | 1 | 5389.0 |  |
| static | sec_tar_extract_traversal | heldout | 1 | 0 | 0 | 1 | 4857.3 |  |
| static | sec_timing_unsafe_signature | heldout | 1 | 0 | 0 | 1 | 4039.6 |  |
| static | sec_tls_verify_disabled | heldout | 1 | 0 | 0 | 1 | 4054.3 |  |
| static | sec_xss_inner_html | heldout | 1 | 1 | 0 | 0 | 4073.6 |  |
| static | sec_yaml_unsafe_loader | heldout | 1 | 1 | 0 | 0 | 4061.8 |  |
| single | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 8707.7 |  |
| single | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 6253.8 |  |
| single | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 5381.2 |  |
| single | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 5494.5 |  |
| single | clean_param_sql_filter | tuning | 0 | 0 | 0 | 0 | 6147.3 |  |
| single | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 6264.1 |  |
| single | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 8151.8 |  |
| single | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 5564.8 |  |
| single | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 5524.8 |  |
| single | logic_average_empty_list | tuning | 1 | 1 | 0 | 0 | 7958.3 |  |
| single | logic_dict_mutation_iteration | tuning | 1 | 1 | 0 | 0 | 7762.5 |  |
| single | logic_is_string_compare | heldout | 1 | 1 | 0 | 0 | 8048.4 |  |
| single | logic_leaderboard_order | heldout | 1 | 1 | 0 | 0 | 6609.8 |  |
| single | logic_missing_await_admin | tuning | 1 | 1 | 0 | 0 | 8929.7 |  |
| single | logic_mutable_default_tags | tuning | 1 | 0 | 0 | 1 | 7814.8 |  |
| single | logic_naive_aware_datetime | heldout | 1 | 1 | 0 | 0 | 8706.9 |  |
| single | logic_none_user_email | heldout | 1 | 1 | 0 | 0 | 8271.9 |  |
| single | logic_overdraft_condition | heldout | 1 | 1 | 0 | 0 | 9865.5 |  |
| single | logic_page_count_floor | tuning | 1 | 1 | 0 | 0 | 7342.4 |  |
| single | logic_retry_off_by_one_go | tuning | 1 | 1 | 0 | 0 | 8536.8 |  |
| single | logic_swallowed_payment_error | heldout | 1 | 1 | 0 | 0 | 9964.1 |  |
| single | logic_unlocked_counter | heldout | 1 | 1 | 0 | 0 | 9131.3 |  |
| single | multi_bulk_import | tuning | 2 | 2 | 0 | 0 | 9227.2 |  |
| single | qual_blocking_sleep_async | heldout | 1 | 1 | 0 | 0 | 7769.4 |  |
| single | qual_busy_retry_loop | tuning | 1 | 1 | 0 | 0 | 8882.7 |  |
| single | qual_file_handle_leak | tuning | 1 | 1 | 0 | 0 | 7983.1 |  |
| single | qual_n_plus_one_orders | tuning | 1 | 1 | 0 | 0 | 8288.7 |  |
| single | qual_quadratic_dedupe | heldout | 1 | 1 | 0 | 0 | 7367.1 |  |
| single | qual_unbounded_export | heldout | 1 | 1 | 0 | 0 | 10936.6 |  |
| single | sec_hardcoded_cloud_key | tuning | 1 | 1 | 0 | 0 | 15083.2 |  |
| single | sec_jwt_signature_off | tuning | 1 | 1 | 0 | 0 | 7920.7 |  |
| single | sec_md5_password_hash | heldout | 1 | 1 | 0 | 0 | 8816.6 |  |
| single | sec_missing_owner_check | heldout | 1 | 1 | 0 | 0 | 9521.2 |  |
| single | sec_open_redirect_login | tuning | 1 | 1 | 0 | 0 | 9461.8 |  |
| single | sec_password_in_logs | tuning | 1 | 1 | 0 | 0 | 7302.3 |  |
| single | sec_path_traversal_download | tuning | 1 | 1 | 0 | 0 | 11368.2 |  |
| single | sec_pickle_cookie_session | heldout | 1 | 1 | 0 | 0 | 8961.0 |  |
| single | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 9534.5 |  |
| single | sec_sql_fstring_search | tuning | 1 | 1 | 0 | 0 | 11136.1 |  |
| single | sec_ssrf_avatar_fetch | tuning | 1 | 1 | 0 | 0 | 8816.1 |  |
| single | sec_tar_extract_traversal | heldout | 1 | 1 | 0 | 0 | 10122.7 |  |
| single | sec_timing_unsafe_signature | heldout | 1 | 1 | 0 | 0 | 8475.2 |  |
| single | sec_tls_verify_disabled | heldout | 1 | 1 | 0 | 0 | 9331.8 |  |
| single | sec_xss_inner_html | heldout | 1 | 1 | 0 | 0 | 9728.1 |  |
| single | sec_yaml_unsafe_loader | heldout | 1 | 1 | 0 | 0 | 9799.1 |  |
| multi | clean_go_defer_close | tuning | 0 | 0 | 0 | 0 | 8637.5 |  |
| multi | clean_hmac_compare_digest | heldout | 0 | 0 | 0 | 0 | 10860.8 |  |
| multi | clean_lock_guarded_counter | heldout | 0 | 0 | 0 | 0 | 7503.7 |  |
| multi | clean_page_count_ceil | tuning | 0 | 0 | 0 | 0 | 7522.5 |  |
| multi | clean_param_sql_filter | tuning | 0 | 0 | 0 | 0 | 7621.2 |  |
| multi | clean_rename_refactor | heldout | 0 | 0 | 0 | 0 | 9005.1 |  |
| multi | clean_subprocess_list_args | heldout | 0 | 0 | 0 | 0 | 14641.9 |  |
| multi | clean_ts_optional_chaining | heldout | 0 | 0 | 0 | 0 | 10008.6 |  |
| multi | clean_yaml_safe_load_defaults | tuning | 0 | 0 | 0 | 0 | 9820.7 |  |
| multi | logic_average_empty_list | tuning | 1 | 1 | 0 | 0 | 17173.3 |  |
| multi | logic_dict_mutation_iteration | tuning | 1 | 1 | 0 | 0 | 22592.7 |  |
| multi | logic_is_string_compare | heldout | 1 | 1 | 0 | 0 | 17749.9 |  |
| multi | logic_leaderboard_order | heldout | 1 | 1 | 0 | 0 | 12185.7 |  |
| multi | logic_missing_await_admin | tuning | 1 | 1 | 0 | 0 | 18947.9 |  |
| multi | logic_mutable_default_tags | tuning | 1 | 1 | 0 | 0 | 12909.3 |  |
| multi | logic_naive_aware_datetime | heldout | 1 | 1 | 0 | 0 | 20983.5 |  |
| multi | logic_none_user_email | heldout | 1 | 1 | 0 | 0 | 14314.4 |  |
| multi | logic_overdraft_condition | heldout | 1 | 1 | 0 | 0 | 16531.5 |  |
| multi | logic_page_count_floor | tuning | 1 | 1 | 0 | 0 | 14539.7 |  |
| multi | logic_retry_off_by_one_go | tuning | 1 | 1 | 0 | 0 | 23282.8 |  |
| multi | logic_swallowed_payment_error | heldout | 1 | 1 | 0 | 0 | 16955.8 |  |
| multi | logic_unlocked_counter | heldout | 1 | 1 | 0 | 0 | 18469.5 |  |
| multi | multi_bulk_import | tuning | 2 | 2 | 0 | 0 | 22316.9 |  |
| multi | qual_blocking_sleep_async | heldout | 1 | 1 | 0 | 0 | 17131.1 |  |
| multi | qual_busy_retry_loop | tuning | 1 | 1 | 0 | 0 | 18162.5 |  |
| multi | qual_file_handle_leak | tuning | 1 | 1 | 0 | 0 | 20260.8 |  |
| multi | qual_n_plus_one_orders | tuning | 1 | 1 | 0 | 0 | 17451.4 |  |
| multi | qual_quadratic_dedupe | heldout | 1 | 1 | 0 | 0 | 15298.7 |  |
| multi | qual_unbounded_export | heldout | 1 | 1 | 0 | 0 | 15996.3 |  |
| multi | sec_hardcoded_cloud_key | tuning | 1 | 1 | 1 | 0 | 21620.9 |  |
| multi | sec_jwt_signature_off | tuning | 1 | 1 | 1 | 0 | 19861.4 |  |
| multi | sec_md5_password_hash | heldout | 1 | 1 | 0 | 0 | 18014.9 |  |
| multi | sec_missing_owner_check | heldout | 1 | 1 | 1 | 0 | 19901.9 |  |
| multi | sec_open_redirect_login | tuning | 1 | 1 | 0 | 0 | 17605.1 |  |
| multi | sec_password_in_logs | tuning | 1 | 1 | 0 | 0 | 15476.8 |  |
| multi | sec_path_traversal_download | tuning | 1 | 1 | 0 | 0 | 18891.6 |  |
| multi | sec_pickle_cookie_session | heldout | 1 | 1 | 0 | 0 | 13160.1 |  |
| multi | sec_shell_injection_thumbnail | heldout | 1 | 1 | 0 | 0 | 12379.8 |  |
| multi | sec_sql_fstring_search | tuning | 1 | 1 | 0 | 0 | 14439.1 |  |
| multi | sec_ssrf_avatar_fetch | tuning | 1 | 1 | 0 | 0 | 21080.2 |  |
| multi | sec_tar_extract_traversal | heldout | 1 | 1 | 0 | 0 | 20156.7 |  |
| multi | sec_timing_unsafe_signature | heldout | 1 | 1 | 0 | 0 | 19231.8 |  |
| multi | sec_tls_verify_disabled | heldout | 1 | 1 | 0 | 0 | 15123.6 |  |
| multi | sec_xss_inner_html | heldout | 1 | 1 | 1 | 0 | 16229.6 |  |
| multi | sec_yaml_unsafe_loader | heldout | 1 | 1 | 0 | 0 | 14563.8 |  |
