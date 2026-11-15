"""Incremental re-review helpers (review/incremental.py): diff narrowing, line
mapping across a push, and the .ido.yml limit rules. No network, no DB."""

from __future__ import annotations

from types import SimpleNamespace

from ido.repo_config import RepoConfig, parse_repo_config
from ido.review.diffmodel import parse_files
from ido.review.incremental import (
    LineMap,
    ReviewPlan,
    _limits,
    changed_lines,
    in_scope,
    narrow_files,
    split_hunks,
    touched_positions,
)

PR_PATCH = """\
@@ -1,3 +1,4 @@
 import os
+import sys

 def a():
@@ -20,2 +21,4 @@
 def b(x):
-    return x
+    if x is None:
+        return 0
+    return x * 2"""

# the push (old head -> new head) only touched function b
PUSH_PATCH = """\
@@ -21,2 +21,4 @@
 def b(x):
+    if x is None:
+        return 0
     return x * 2"""


class TestHunks:
    def test_split_keeps_raw_text_and_ranges(self) -> None:
        hunks = split_hunks(PR_PATCH)
        assert [h.new_range for h in hunks] == [(1, 4), (21, 24)]
        assert hunks[1].text.startswith("@@ -20,2 +21,4 @@")
        assert changed_lines(PR_PATCH) == 5

    def test_touched_positions_include_additions_and_deletion_points(self) -> None:
        assert touched_positions(PUSH_PATCH) == {22, 23}
        deletion = "@@ -5,3 +5,2 @@\n a\n-b\n c"
        assert touched_positions(deletion) == {5, 6}


class TestNarrow:
    def test_touched_file_is_sent_whole_and_scope_is_the_touched_hunk(self) -> None:
        files = [{"filename": "src/app.py", "status": "modified", "patch": PR_PATCH}]
        cmp = [{"filename": "src/app.py", "status": "modified", "patch": PUSH_PATCH}]
        narrowed, kept = narrow_files(files, cmp)
        assert kept == {("src/app.py", 21, 24)}
        parsed = parse_files(narrowed)
        # the whole touched file is sent (other hunks = read-only context);
        # anchors are the PR diff's own new-side lines (commentable on GitHub)
        assert len(parsed) == 1 and len(parsed[0].hunks) == 2
        hunk = parsed[0].hunks[1]
        assert hunk.new_start == 21 and hunk.changed_new_lines == [22, 23, 24]
        assert in_scope(kept, "src/app.py", 22) and not in_scope(kept, "src/app.py", 2)

    def test_untouched_file_is_dropped_and_patchless_file_kept_whole(self) -> None:
        files = [
            {"filename": "a.py", "patch": PR_PATCH},
            {"filename": "b.py", "patch": PR_PATCH},
        ]
        cmp = [{"filename": "b.py", "status": "modified"}]  # no patch: too large
        narrowed, _ = narrow_files(files, cmp)
        assert [f["filename"] for f in narrowed] == ["b.py"]
        assert narrowed[0]["patch"].count("@@ -") == 2

    def test_push_outside_every_pr_hunk_keeps_nothing(self) -> None:
        files = [{"filename": "a.py", "patch": PR_PATCH}]
        cmp = [{"filename": "a.py", "patch": "@@ -10,1 +10,2 @@\n x\n+y"}]
        narrowed, kept = narrow_files(files, cmp)
        assert narrowed == [] and kept == set()


class TestLineMap:
    def test_lines_move_with_code_added_above(self) -> None:
        cmp = [{"filename": "f.py", "patch": "@@ -1,2 +1,4 @@\n a\n+n1\n+n2\n b"}]
        m = LineMap(cmp)
        assert m.line("f.py", 1) == 1
        assert m.line("f.py", 2) == 4  # context line inside the hunk
        assert m.line("f.py", 30) == 32  # below the hunk
        assert m.line("other.py", 7) == 7  # untouched file

    def test_pure_insertion_hunk(self) -> None:
        m = LineMap([{"filename": "f.py", "patch": "@@ -5,0 +6,2 @@\n+x\n+y"}])
        assert m.line("f.py", 5) == 5
        assert m.line("f.py", 6) == 8

    def test_deleted_line_maps_to_none_and_renames_follow(self) -> None:
        cmp = [
            {"filename": "f.py", "patch": "@@ -3,3 +3,2 @@\n a\n-gone\n c"},
            {"filename": "new.py", "previous_filename": "old.py", "status": "renamed"},
        ]
        m = LineMap(cmp)
        assert m.line("f.py", 4) is None
        assert m.line("f.py", 5) == 4
        assert m.path("old.py") == "new.py"
        assert m.line("old.py", 9) is None  # renamed with no patch: unknown

    def test_plan_maps_only_findings_of_the_last_reviewed_commit(self) -> None:
        plan = ReviewPlan(mode="incremental", reason="", files_data=[], base_sha="aaa1111")
        plan.line_map = LineMap([{"filename": "f.py", "patch": "@@ -1,1 +1,3 @@\n a\n+b\n+c"}])
        assert plan.map_earlier("f.py", "aaa1111", 5) == 7
        assert plan.map_earlier("f.py", "older00", 5) == 5


class TestLimits:
    def _settings(self, per_hour: int, per_pr: float) -> SimpleNamespace:
        return SimpleNamespace(rereview_max_per_hour=per_hour, rereview_max_usd_per_pr=per_pr)

    def test_repo_config_can_only_tighten(self) -> None:
        loose = RepoConfig(rereview_max_per_hour=50, rereview_max_usd_per_pr=100.0)
        assert _limits(self._settings(6, 1.0), loose) == (6, 1.0)
        tight = RepoConfig(rereview_max_per_hour=2, rereview_max_usd_per_pr=0.2)
        assert _limits(self._settings(6, 1.0), tight) == (2, 0.2)
        # server "no limit" (0): the repository may still set one
        assert _limits(self._settings(0, 0.0), tight) == (2, 0.2)
        assert _limits(self._settings(0, 0.0), RepoConfig()) == (0, 0.0)

    def test_ido_yml_keys_are_validated(self) -> None:
        cfg = parse_repo_config(
            "incremental: false\nrereview_max_per_hour: 3\nrereview_max_usd_per_pr: 0.25\n"
        )
        assert cfg.incremental is False
        assert (cfg.rereview_max_per_hour, cfg.rereview_max_usd_per_pr) == (3, 0.25)
        assert cfg.issues == []
        bad = parse_repo_config(
            "incremental: maybe\nrereview_max_per_hour: 0\nrereview_max_usd_per_pr: -1\n"
        )
        assert bad.incremental is None
        assert bad.rereview_max_per_hour is None and bad.rereview_max_usd_per_pr is None
        assert len(bad.issues) == 3

    def test_saved_cost_estimate(self) -> None:
        plan = ReviewPlan(
            mode="incremental",
            reason="",
            files_data=[],
            full_lines=100,
            sent_lines=20,
            saved_cap_usd=1.0,
        )
        meta = plan.meta(reviewed_sha="b" * 40, cost_usd=0.01)
        assert meta["saved_usd_estimate"] == 0.04
        full = ReviewPlan(mode="full", reason="", files_data=[], full_lines=100, sent_lines=100)
        assert full.meta(reviewed_sha="b" * 40, cost_usd=0.01)["saved_usd_estimate"] == 0.0


class TestReviewFixesUnit:
    def test_pure_rename_maps_path_and_keeps_lines(self) -> None:
        cmp = [
            {
                "filename": "new.py",
                "previous_filename": "old.py",
                "status": "renamed",
                "changes": 0,
            }
        ]
        m = LineMap(cmp)
        assert m.path("old.py") == "new.py"
        assert m.line("old.py", 9) == 9
        narrowed, kept = narrow_files([{"filename": "new.py", "patch": PR_PATCH}], cmp)
        assert narrowed == [] and kept == set()

    def test_findings_of_older_commits_get_their_own_cached_map(self) -> None:
        class Gh:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def compare_commits(self, repo: str, base: str, head: str) -> dict:
                self.calls.append((base, head))
                return {
                    "status": "ahead",
                    "files": [
                        {"filename": "f.py", "patch": "@@ -1,1 +1,30 @@\n a\n" + "+x\n" * 29}
                    ],
                }

        gh = Gh()
        plan = ReviewPlan(
            mode="incremental",
            reason="",
            files_data=[],
            base_sha="b" * 40,
            head_sha="c" * 40,
            repo_full_name="o/r",
            github=gh,
        )
        plan.line_map = LineMap([])
        older = "a" * 40
        assert plan.locate("f.py", older, 5) == ("f.py", 34)
        assert plan.locate("f.py", older, 6) == ("f.py", 35)
        assert gh.calls == [(older, "c" * 40)]  # one compare per anchor commit
        assert plan.locate("f.py", "b" * 40, 5) == ("f.py", 5)  # last reviewed: own map

    def test_saved_estimate_is_capped_and_limit_skips_save_nothing(self) -> None:
        plan = ReviewPlan(
            mode="incremental",
            reason="",
            files_data=[],
            full_lines=1000,
            sent_lines=1,
            saved_cap_usd=0.02,
        )
        assert plan.meta(reviewed_sha="b" * 40, cost_usd=0.01)["saved_usd_estimate"] == 0.02
        paused = ReviewPlan(
            mode="skip", reason="", files_data=[], skip_kind="limit_hourly", saved_usd_estimate=0.5
        )
        assert paused.meta(reviewed_sha="")["saved_usd_estimate"] == 0.0
