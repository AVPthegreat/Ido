"""Validation chain: every check, pass and fail, against real git."""

from __future__ import annotations

from ido.fixes.worker import validate_patch

ORIG = "def average(total, n):\n    return total / n\n"

GOOD_PATCH = (
    "--- a/src/math.py\n"
    "+++ b/src/math.py\n"
    "@@ -1,2 +1,2 @@\n"
    " def average(total, n):\n"
    "-    return total / n\n"
    "+    return total / n if n else 0.0\n"
)


class TestValidatePatch:
    def test_good_patch_passes_all_checks(self) -> None:
        checks = validate_patch(
            GOOD_PATCH, expected_path="src/math.py", original=ORIG, max_lines=200
        )
        by_name = {c["check"]: c for c in checks}
        assert all(c["result"] == "pass" for c in checks)
        assert set(by_name) == {"patch_size", "single_file", "git_apply_check", "syntax_check"}

    def test_empty_patch_fails_fast(self) -> None:
        checks = validate_patch("", expected_path="src/math.py", original=ORIG, max_lines=200)
        assert checks[0]["result"] == "fail"
        assert checks[0]["check"] == "patch_size"

    def test_oversized_patch_rejected(self) -> None:
        lines = [
            "@@ -1,2 +1,2 @@",
            " def average(total, n):",
            "-    return total / n",
            "+    return total / n if n else 0.0",
        ]
        big = "--- a/src/math.py\n+++ b/src/math.py\n" + "\n".join(lines) + "\n"
        checks = validate_patch(big, expected_path="src/math.py", original=ORIG, max_lines=4)
        size = next(c for c in checks if c["check"] == "patch_size")
        assert size["result"] == "fail"

    def test_wrong_file_rejected(self) -> None:
        checks = validate_patch(
            GOOD_PATCH, expected_path="src/other.py", original=ORIG, max_lines=200
        )
        single = next(c for c in checks if c["check"] == "single_file")
        assert single["result"] == "fail"

    def test_corrupt_patch_fails_git_apply(self) -> None:
        bad = "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,99 +1,99 @@\n nonsense\n"
        checks = validate_patch(bad, expected_path="src/math.py", original=ORIG, max_lines=200)
        git = next(c for c in checks if c["check"] == "git_apply_check")
        assert git["result"] == "fail"

    def test_syntax_broken_patch_rejected(self) -> None:
        broken = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,2 +1,2 @@\n"
            " def average(total, n):\n"
            "-    return total / n\n"
            "+    return total / n if n else\n"  # syntax error
        )
        checks = validate_patch(broken, expected_path="src/math.py", original=ORIG, max_lines=200)
        syntax = next(c for c in checks if c["check"] == "syntax_check")
        assert syntax["result"] == "fail"

    def test_non_python_skips_syntax(self) -> None:
        md_patch = "--- a/docs/x.md\n+++ b/docs/x.md\n@@ -1,1 +1,2 @@\n hello\n+world\n"
        checks = validate_patch(
            md_patch, expected_path="docs/x.md", original="hello\n", max_lines=200
        )
        syntax = next(c for c in checks if c["check"] == "syntax_check")
        assert syntax["result"] == "skip"
