──────────────────────────────────────────────────────────────────────────────
PR (d) Production error: ZeroDivisionError in shop/reports.py
──────────────────────────────────────────────────────────────────────────────
┌─ fix PR opened by Ido: Ido prod fix: ZeroDivisionError in shop/reports.py (PF-ID001) (ido/fix/prod-pf-id001 -> main)
## Production error PF-ID001

**ZeroDivisionError**: division by zero
Seen 1x in production, deployed commit `4420f33df3ee`.

### Stack (mapped to this repository)
- `shop/reports.py:11` in `average_order_value`
- `app.py:11` in `daily_report`

### Suspect change
- commit `c3af64ae9d2e` (found by blame), PR 7: Daily order reports

### Root cause (model)
A day with no orders reaches len(orders) == 0 on line 11 of shop/reports.py (introduced by PR 7, 'Daily order reports').

### Proof (sandbox, isolation: <host sandbox layers>)
- regression test fails before the fix: True (raised the production error type at the production crash site: True, `builtins.ZeroDivisionError` from `shop/reports.py:11 in average_order_value`)
- regression test passes after the fix: True
- repository tests: passed
- regression test vetted (allowlist, does not read the fixed file): True
- independent verifier agrees: True (Guards the empty day that caused the division.)

### Confidence 1.00

| signal | value | weight | adds |
|---|---|---|---|
| regression_proven | 1.00 | 0.40 | 0.400 |
| existing_tests | 1.00 | 0.15 | 0.150 |
| verifier_agrees | 1.00 | 0.15 | 0.150 |
| small_fix | 1.00 | 0.10 | 0.100 |
| frames_only | 1.00 | 0.10 | 0.100 |
| no_risky_paths | 1.00 | 0.10 | 0.100 |
| model_self_rating | 0.90 | 0.00 | 0.000 |

### Auto-merge gates
- pass: kill_switch_off (off)
- pass: repo_opted_in (opted in)
- pass: language_auto_merge_allowed (Python fix and test)
- pass: trusted_origin (generic webhook signed with the per-repository key (python))
- pass: release_verified (the release is the default branch head)
- pass: frames_verified (every application frame is a file:line at the release)
- pass: release_fresh (release is 0 commits behind the head; every frame file is unchanged)
- pass: regression_proven (failed before the fix (production error type and cause, at the production crash site), passed after it)
- pass: test_vetted (allowlisted, does not read the fixed file)
- pass: confidence (1.00 vs threshold 0.90)
- pass: fix_in_stack_frames (the fixed file is in the mapped stack trace)
- pass: source_files_only (application source files only)
- pass: fix_not_in_tests (the fixed file is application code, not a test)
- pass: no_risky_paths (none)
- pass: no_sensitive_constructs (only lines inside function bodies changed; no import, decorator, constant or dangerous construct)
- pass: diff_small (7 changed lines (fix + test) vs limit 60)
- pass: base_matches_deploy (same file at deploy and at fix base)
- pass: required_checks (required: test)

All gates pass so far: Ido merges this PR automatically once the required CI checks are green (and only if this branch still holds Ido's commit).

Ido created this branch; no developer branch was touched. Formula and gates: docs/prodfix.md.
└────────────────────────────────────────
┌─ merged by Ido (squash, pinned to e6392c61d301)
Ido prod fix: ZeroDivisionError (PF-ID001)

Automated production fix by Ido, incident PF-ID001.
Merged at e6392c61d301 after every auto-merge gate passed.
└────────────────────────────────────────
┌─ evidence comment on the fix PR
## Ido auto-merged this fix (PF-ID001)

Confidence **1.00**; every gate held:
- pass: kill_switch_off (off)
- pass: repo_opted_in (opted in)
- pass: language_auto_merge_allowed (Python fix and test)
- pass: trusted_origin (generic webhook signed with the per-repository key (python))
- pass: release_verified (the release is the default branch head)
- pass: frames_verified (every application frame is a file:line at the release)
- pass: release_fresh (release is 0 commits behind the head; every frame file is unchanged)
- pass: regression_proven (failed before the fix (production error type and cause, at the production crash site), passed after it)
- pass: test_vetted (allowlisted, does not read the fixed file)
- pass: confidence (1.00 vs threshold 0.90)
- pass: fix_in_stack_frames (the fixed file is in the mapped stack trace)
- pass: source_files_only (application source files only)
- pass: fix_not_in_tests (the fixed file is application code, not a test)
- pass: no_risky_paths (none)
- pass: no_sensitive_constructs (only lines inside function bodies changed; no import, decorator, constant or dangerous construct)
- pass: diff_small (7 changed lines (fix + test) vs limit 60)
- pass: base_matches_deploy (same file at deploy and at fix base)
- pass: required_checks (required: test)
- pass: ci_green (passed: test)

Evidence:
- regression test failed before the fix and passed after it (sandbox isolation: <host sandbox layers>)
- repository tests: passed
- independent verifier agreed: True
- merged as `2391f8596637`, pinned to Ido's proven commit `e6392c61d301`

**Undo in one click:** [open the revert PR](https://github.com/ido-demo/kirana-shop/compare/main...ido/fix/revert-pf-id001?expand=1)

Audit event `prodfix_auto_merged` records this decision.
└────────────────────────────────────────
incident status: merged
timings: fix pr opened <t> s · total <t> s
