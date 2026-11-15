"""Validation chain: every check, pass and fail, against real git."""

from __future__ import annotations

import shutil

import pytest

from ido.fixes.worker import (
    FixTarget,
    _checks_line,
    build_fix_user_prompt,
    normalize_patch,
    preview_fence,
    propose_patch,
    syntax_check,
    validate_patch,
)
from ido.llm.client import FakeLLM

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
        assert set(by_name) == {
            "patch_size",
            "single_file",
            "patch_shape",
            "git_apply_check",
            "syntax_check",
        }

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

    def test_unanchored_pure_insertion_rejected(self) -> None:
        # zero context, no removed line: --unidiff-zero would place it by line
        # number alone, so a miscounted guard lands anywhere
        patch = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,0 +2,1 @@\n"
            "+    assert n, 'n must be non-zero'\n"
        )
        checks = validate_patch(patch, expected_path="src/math.py", original=ORIG, max_lines=200)
        shape = next(c for c in checks if c["check"] == "patch_shape")
        assert shape["result"] == "fail"
        assert "anchor" in shape["detail"]

    def test_zero_context_replacement_is_anchored(self) -> None:
        # a removed line is verified by git, so a zero-context swap is fine
        patch = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -2,1 +2,1 @@\n"
            "-    return total / n\n+    return total / n if n else 0.0\n"
        )
        checks = validate_patch(patch, expected_path="src/math.py", original=ORIG, max_lines=200)
        assert all(c["result"] == "pass" for c in checks)

    @pytest.mark.parametrize(
        "header",
        [
            "deleted file mode 100644\n",
            "old mode 100644\nnew mode 100755\n",
            "rename from src/math.py\nrename to src/math.py\n",
        ],
    )
    def test_file_level_operations_rejected(self, header: str) -> None:
        patch = "diff --git a/src/math.py b/src/math.py\n" + header + GOOD_PATCH
        checks = validate_patch(patch, expected_path="src/math.py", original=ORIG, max_lines=200)
        shape = next(c for c in checks if c["check"] == "patch_shape")
        assert shape["result"] == "fail"

    def test_file_deletion_rejected(self) -> None:
        # the old check only matched '+++ b/' paths, so a deletion slipped past
        patch = (
            "--- a/src/math.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n"
            "-def average(total, n):\n-    return total / n\n"
        )
        checks = validate_patch(patch, expected_path="src/math.py", original=ORIG, max_lines=200)
        assert any(c["result"] == "fail" for c in checks)
        shape = next(c for c in checks if c["check"] == "patch_shape")
        assert shape["result"] == "fail"


class TestSyntaxCheck:
    def test_file_that_never_parsed_is_skipped_not_blamed(self) -> None:
        before = "{% if x %}\nprint('hi')\n{% endif %}\n"
        after = before.replace("hi", "hello")
        result = syntax_check("tpl.py", before, after)
        assert result["result"] == "skip"

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_js_break_detected(self) -> None:
        before = "function f(a) {\n  return a + 1;\n}\n"
        assert syntax_check("x.js", before, before)["result"] == "pass"
        broken = syntax_check("x.js", before, before.replace("a + 1;", "a + ;"))
        assert broken["result"] == "fail"

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_js_es_module_parses(self) -> None:
        before = "import x from './x.js';\nexport const y = x;\n"
        assert syntax_check("m.js", before, before)["result"] == "pass"

    def test_other_language_skipped_and_named(self) -> None:
        result = syntax_check("a.go", "package a\n", "package a\n")
        assert result["result"] == "skip"
        assert "no syntax checker" in result["detail"]


TARGET = FixTarget(
    external_key="F-AAAAA",
    severity="high",
    category="logic",
    title="Division by zero",
    description="n can be 0",
    suggested_fix="",
    file_path="src/math.py",
    line_start=2,
    line_end=2,
)


class TestProposePatch:
    def test_prompt_names_the_flagged_lines(self) -> None:
        user = build_fix_user_prompt(TARGET, ORIG)
        assert "location: src/math.py line 2" in user

    def test_empty_patch_means_no_fix_and_no_crash(self) -> None:
        # the prompt's documented "no safe fix" answer used to fail the schema
        llm = FakeLLM([{"patch": ""}])
        proposal = propose_patch(llm, target=TARGET, original=ORIG, max_lines=200)
        assert proposal.patch == ""
        assert not proposal.presented

    def test_good_patch_is_presented(self) -> None:
        llm = FakeLLM([{"patch": GOOD_PATCH}])
        proposal = propose_patch(llm, target=TARGET, original=ORIG, max_lines=200)
        assert proposal.presented

    def test_checks_line_names_skips(self) -> None:
        checks = validate_patch(
            "--- a/a.go\n+++ b/a.go\n@@ -1,1 +1,1 @@\n-package a\n+package b\n",
            expected_path="a.go",
            original="package a\n",
            max_lines=200,
        )
        line = _checks_line(checks)
        assert "Not checked: syntax_check (no syntax checker" in line
        assert "all" not in line.split(".")[0]


ORIG_BLANK = "def average(total, n):\n    return total / n\n\n\ndef other():\n    pass\n"


class TestNormalizePatch:
    def test_trailing_blank_context_survives(self) -> None:
        # the old .strip() removed the final " \n" context line, so git apply
        # called the patch corrupt and a correct fix was refused
        patch = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,4 +1,4 @@\n"
            " def average(total, n):\n-    return total / n\n"
            "+    return total / n if n else 0.0\n \n \n"
        )
        assert "corrupt" in _git_detail(patch.strip() + "\n")
        fixed = normalize_patch(patch)
        checks = validate_patch(
            fixed, expected_path="src/math.py", original=ORIG_BLANK, max_lines=200
        )
        assert all(c["result"] == "pass" for c in checks), checks

    def test_model_that_dropped_blank_context_is_repaired(self) -> None:
        stripped = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,4 +1,4 @@\n"
            " def average(total, n):\n-    return total / n\n"
            "+    return total / n if n else 0.0\n"
        )
        checks = validate_patch(
            normalize_patch(stripped),
            expected_path="src/math.py",
            original=ORIG_BLANK,
            max_lines=200,
        )
        assert all(c["result"] == "pass" for c in checks), checks

    def test_wrong_guess_still_fails_safely(self) -> None:
        # the header claims 2 more context lines, but they are not blank in the file
        stripped = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -4,3 +4,3 @@\n"
            "-def other():\n+def other_fixed():\n"
        )
        checks = validate_patch(
            normalize_patch(stripped),
            expected_path="src/math.py",
            original=ORIG_BLANK,
            max_lines=200,
        )
        git = next(c for c in checks if c["check"] == "git_apply_check")
        assert git["result"] == "fail"

    def test_leading_blank_lines_and_empty(self) -> None:
        assert normalize_patch("\n\n" + GOOD_PATCH + "\n\n") == GOOD_PATCH
        assert normalize_patch("  \n\n") == ""


def _git_detail(patch: str) -> str:
    checks = validate_patch(patch, expected_path="src/math.py", original=ORIG_BLANK, max_lines=200)
    return next(c for c in checks if c["check"] == "git_apply_check")["detail"]


def _shape(patch: str, original: str = ORIG) -> dict:
    checks = validate_patch(patch, expected_path="src/math.py", original=original, max_lines=200)
    return next(c for c in checks if c["check"] == "patch_shape")


class TestStrictGrammar:
    def test_hunk_hidden_from_the_preview_is_refused(self) -> None:
        # git apply ignores text between file sections, GitHub renders it: the
        # fence + HTML comment would hide hunk A from the approver
        hidden = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,1 +1,1 @@\n"
            "-def average(total, n):\n+def average(total, n):  # hunk A\n"
            "```\n<!--\n```diff\n"
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -2,1 +2,1 @@\n"
            "-    return total / n\n+    return total / n if n else 0.0\n"
        )
        shape = _shape(hidden)
        assert shape["result"] == "fail"
        assert "not diff syntax" in shape["detail"]

    def test_text_before_the_first_header_is_refused(self) -> None:
        assert _shape("Here is the fix:\n" + GOOD_PATCH)["result"] == "fail"

    def test_anchoring_bypass_with_empty_line_and_second_section(self) -> None:
        # an empty line after an unanchored hunk used to count as context
        bypass = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -2,0 +3 @@\n"
            "+    evil()\n\n"
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,1 +1,1 @@\n"
            "-def average(total, n):\n+def average(total, n):\n"
        )
        assert _shape(bypass)["result"] == "fail"

    def test_hunk_counts_must_match_header(self) -> None:
        too_long = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -2,1 +2,1 @@\n"
            "-    return total / n\n+    return total / n if n else 0.0\n+    extra\n"
        )
        assert _shape(too_long)["result"] == "fail"
        too_short = (
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,2 +1,2 @@\n def average(total, n):\n"
        )
        assert _shape(too_short)["result"] == "fail"

    def test_no_newline_marker_and_git_headers_allowed(self) -> None:
        orig = "def average(total, n):\n    return total / n"
        patch = (
            "diff --git a/src/math.py b/src/math.py\nindex 1111111..2222222 100644\n"
            "--- a/src/math.py\n+++ b/src/math.py\n@@ -1,2 +1,2 @@\n"
            " def average(total, n):\n-    return total / n\n\\ No newline at end of file\n"
            "+    return total / n if n else 0.0\n\\ No newline at end of file\n"
        )
        checks = validate_patch(patch, expected_path="src/math.py", original=orig, max_lines=200)
        assert all(c["result"] == "pass" for c in checks), checks

    def test_preview_fence_outlasts_backticks_in_the_patch(self) -> None:
        assert preview_fence(GOOD_PATCH) == "```"
        assert preview_fence("+ s = '`````'\n") == "``````"


class TestNodeTimeout:
    def test_timeout_on_the_patched_file_fails_the_check(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        import ido.fixes.worker as worker

        real = subprocess.run
        calls = {"n": 0}

        def fake_run(cmd, *a, **k):
            if cmd and cmd[-1].endswith(".js") and "--check" in cmd:
                calls["n"] += 1
                if calls["n"] == 2:  # the patched file
                    raise subprocess.TimeoutExpired(cmd, 20)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real(cmd, *a, **k)

        monkeypatch.setattr(worker.shutil, "which", lambda _n: "/usr/bin/node")
        monkeypatch.setattr(worker.subprocess, "run", fake_run)
        result = syntax_check("x.js", "let a = 1;\n", "let a = 2;\n")
        assert result["result"] == "fail"
        assert "timed out" in result["detail"]

    def test_timeout_on_the_original_skips_with_an_honest_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        import ido.fixes.worker as worker

        def fake_run(cmd, *a, **k):
            raise subprocess.TimeoutExpired(cmd, 20)

        monkeypatch.setattr(worker.shutil, "which", lambda _n: "/usr/bin/node")
        monkeypatch.setattr(worker.subprocess, "run", fake_run)
        result = syntax_check("x.js", "let a = 1;\n", "let a = 2;\n")
        assert result["result"] == "skip"
        assert "timed out" in result["detail"]
        assert "not installed" not in result["detail"]
