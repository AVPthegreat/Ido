# bench_v1: labelled known-bug PR benchmark

45 pull-request cases, 37 known bugs, for `ido eval run` (spec BR-010, "Evaluation",
"ML Evaluation": a labelled known-bug PR dataset with a held-out portion).

## Provenance and licence

- **Hand-built for Ido.** Every file is original code written for this benchmark; every bug is
  **planted** and labelled by hand. No third-party code is copied, so the dataset carries the
  repository's own licence.
- Each bug mirrors a well-known weakness class (CWE id where one applies, e.g. CWE-89 SQL injection,
  CWE-22 path traversal incl. the CVE-2007-4559 tarfile class, CWE-502 unsafe deserialization).
- Why not a public dataset: the Qodo "PR-Review-Bench" repo the old adapter pointed at
  (`qodo-ai/pr-review-bench`) returned 404 on 12 Nov 2026, and real CVE-fix commits would need
  per-repo licence checks and full-repo context we cannot ship in time. `eval/adapters/qodo_bench.py`
  stays for when a licensed copy is available (its PR-number bug is fixed).
- Limitation, said plainly: planted bugs in small files are easier than bugs in real PRs, and the
  authors of the benchmark also wrote Ido. Treat the numbers as a lower bound on difficulty, not as
  production precision.

## Composition

| area | cases | bugs |
|---|---|---|
| security | 16 | 16 |
| logic (correctness, concurrency) | 13 | 13 |
| quality (performance, resource use) | 6 | 6 |
| mixed (2 bugs, 2 files) | 1 | 2 |
| clean (no bug; several bait false positives: parameterised SQL, list-arg subprocess, compare_digest, yaml.safe_load) | 9 | 0 |

Languages: Python (most), TypeScript, JavaScript, Go.

**Splits** (deterministic, stratified per area): `tuning` = 21 cases for prompt/threshold tuning,
`heldout` = 24 cases that must not be used for tuning; headline numbers are quoted on `heldout`.

## Files

- `cases/<case_id>.json`: `base_files` / `head_files` (full trees), `files` (GitHub PR-files shape,
  unified patches), `ground_truth` (`file_path`, `line_start`, `line_end`, `category`, `severity`,
  `bug_type`, `cwe`, `why`), `split`, `group`, `provenance`.
- `manifest.json`: counts and the split lists.
- Source of truth: `scripts/bench_v1_cases.py`; build with `uv run python scripts/build_bench_v1.py`.
  Bug lines are resolved from an `anchor` substring and checked to sit inside a changed hunk (the
  same rule G0 applies to findings). `tests/integration/test_bench.py` fails if the committed JSON
  drifts from the generator.

## Cases

| group | case | split | language | bug(s) |
|---|---|---|---|---|
| clean | clean_go_defer_close | tuning | go | none |
| clean | clean_hmac_compare_digest | heldout | python | none |
| clean | clean_lock_guarded_counter | heldout | python | none |
| clean | clean_page_count_ceil | tuning | python | none |
| clean | clean_param_sql_filter | tuning | python | none |
| clean | clean_rename_refactor | heldout | python | none |
| clean | clean_subprocess_list_args | heldout | python | none |
| clean | clean_ts_optional_chaining | heldout | typescript | none |
| clean | clean_yaml_safe_load_defaults | tuning | python | none |
| logic | logic_average_empty_list | tuning | python | division-by-zero (CWE-369) |
| logic | logic_dict_mutation_iteration | tuning | python | mutation-during-iteration |
| logic | logic_is_string_compare | heldout | python | identity-vs-equality (CWE-597) |
| logic | logic_leaderboard_order | heldout | python | wrong-sort-order |
| logic | logic_missing_await_admin | tuning | javascript | missing-await |
| logic | logic_mutable_default_tags | tuning | python | mutable-default |
| logic | logic_naive_aware_datetime | heldout | python | naive-aware-compare |
| logic | logic_none_user_email | heldout | python | null-dereference (CWE-476) |
| logic | logic_overdraft_condition | heldout | python | inverted-condition (CWE-697) |
| logic | logic_page_count_floor | tuning | python | off-by-one (CWE-193) |
| logic | logic_retry_off_by_one_go | tuning | go | off-by-one (CWE-193) |
| logic | logic_swallowed_payment_error | heldout | python | swallowed-exception (CWE-390) |
| logic | logic_unlocked_counter | heldout | python | race-condition (CWE-362) |
| mixed | multi_bulk_import | tuning | python | off-by-one (CWE-193), sql-injection (CWE-89) |
| quality | qual_blocking_sleep_async | heldout | python | blocking-call-in-async |
| quality | qual_busy_retry_loop | tuning | python | retry-without-backoff (CWE-400) |
| quality | qual_file_handle_leak | tuning | python | resource-leak (CWE-775) |
| quality | qual_n_plus_one_orders | tuning | python | n-plus-one |
| quality | qual_quadratic_dedupe | heldout | python | quadratic-membership |
| quality | qual_unbounded_export | heldout | python | unbounded-query (CWE-400) |
| security | sec_hardcoded_cloud_key | tuning | python | hardcoded-secret (CWE-798) |
| security | sec_jwt_signature_off | tuning | python | auth-bypass (CWE-347) |
| security | sec_md5_password_hash | heldout | python | weak-password-hash (CWE-916) |
| security | sec_missing_owner_check | heldout | python | missing-authorization (CWE-639) |
| security | sec_open_redirect_login | tuning | python | open-redirect (CWE-601) |
| security | sec_password_in_logs | tuning | python | sensitive-data-in-logs (CWE-532) |
| security | sec_path_traversal_download | tuning | python | path-traversal (CWE-22) |
| security | sec_pickle_cookie_session | heldout | python | unsafe-deserialization (CWE-502) |
| security | sec_shell_injection_thumbnail | heldout | python | command-injection (CWE-78) |
| security | sec_sql_fstring_search | tuning | python | sql-injection (CWE-89) |
| security | sec_ssrf_avatar_fetch | tuning | python | ssrf (CWE-918) |
| security | sec_tar_extract_traversal | heldout | python | path-traversal (CWE-22) |
| security | sec_timing_unsafe_signature | heldout | python | timing-attack (CWE-208) |
| security | sec_tls_verify_disabled | heldout | python | tls-verification-disabled (CWE-295) |
| security | sec_xss_inner_html | heldout | typescript | xss (CWE-79) |
| security | sec_yaml_unsafe_loader | heldout | python | unsafe-deserialization (CWE-502) |
