"""Diff parser: hunk ranges, changed-line tracking, anchor validity."""

from __future__ import annotations

import pytest

from ido.review.diffmodel import parse_files, parse_patch

PATCH = """\
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,4 @@ def run(self):
     old_context()
-    removed_line()
+    added_one()
+    added_two()
     tail_context()
@@ -40,1 +42,1 @@ class Other:
-    a = 1
+    a = 2
"""


class TestParsePatch:
    def test_hunks_and_ranges(self) -> None:
        fd = parse_patch(PATCH)
        assert fd.new_path == "src/app.py"
        assert fd.old_path == "src/app.py"
        assert len(fd.hunks) == 2
        first, second = fd.hunks
        assert (first.new_start, first.new_lines) == (10, 4)
        assert (second.new_start, second.new_lines) == (42, 1)
        assert first.changed_new_lines == [11, 12]  # the + lines on the new side
        assert second.changed_new_lines == [42]
        assert fd.additions == 3
        assert fd.deletions == 2

    def test_anchor_inside_hunk(self) -> None:
        fd = parse_patch(PATCH)
        assert fd.is_new_side_range(10, 13) is True  # within first hunk (10..13)
        assert fd.is_new_side_range(42, 42) is True

    def test_anchor_outside_every_hunk_is_invalid(self) -> None:
        fd = parse_patch(PATCH)
        assert fd.is_new_side_range(1, 5) is False
        assert fd.is_new_side_range(20, 30) is False

    def test_anchor_spanning_two_hunks_is_invalid(self) -> None:
        fd = parse_patch(PATCH)
        assert fd.is_new_side_range(13, 42) is False

    def test_reversed_range_is_invalid(self) -> None:
        fd = parse_patch(PATCH)
        assert fd.is_new_side_range(12, 11) is False

    def test_missing_path_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_patch("@@ -1,1 +1,1 @@\n+x\n")


class TestParseFiles:
    def test_skips_binary_and_overlarge(self) -> None:
        files = parse_files(
            [
                {"filename": "logo.png", "status": "added"},  # no patch key
                {"filename": "src/a.py", "status": "modified", "patch": PATCH},
            ]
        )
        # filename from the API wins over the patch header
        assert [f.new_path for f in files] == ["src/a.py"]

    def test_malformed_patch_is_skipped_not_fatal(self) -> None:
        files = parse_files(
            [
                {"filename": "weird.txt", "status": "modified", "patch": "not a diff"},
            ]
        )
        assert files == []
