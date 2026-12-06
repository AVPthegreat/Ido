"""Sanitizer + poster formatting: nothing dangerous or noisy leaves Ido."""

from __future__ import annotations

import re

from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import sanitize_comment
from ido.llm.schema import FindingDraft
from ido.review.poster import format_inline_comment, format_summary, post_review
from ido.verify.gate import GatedFinding


class TestSanitize:
    def test_strips_html(self) -> None:
        assert "<script>" not in sanitize_comment("hi <script>alert(1)</script> there")

    def test_strips_images_and_links(self) -> None:
        out = sanitize_comment("see ![img](http://x/y.png) and [click](http://evil)")
        assert "http://" not in out
        assert "click" in out

    def test_strips_mentions(self) -> None:
        out = sanitize_comment("hey @someone look at @user-1")
        assert not re.search(r"@[A-Za-z0-9]", out)  # no live mention
        # sanitizer v3 (#43) removes a mention outright (stricter than #40's
        # zero-width joiner, which kept the name readable)

    def test_caps_length(self) -> None:
        out = sanitize_comment("x" * 5000, max_chars=100)
        assert len(out) == 100
        assert out.endswith("…")

    def test_keeps_safe_markdown(self) -> None:
        out = sanitize_comment("**bold** and `code` and:\n- item")
        assert "**bold**" in out and "`code`" in out


def _gated(**kw) -> GatedFinding:
    base = dict(
        file_path="src/a.py",
        line_start=3,
        line_end=4,
        category="security",
        severity="high",
        title="SQL injection in query()",
        description="User input is interpolated into the SQL string.",
        evidence=["cur.execute(f'SELECT {user_input}')"],
        suggested_fix="Use parameterized query.",
        confidence=0.9,
    )
    base.update(kw)
    return GatedFinding(draft=FindingDraft(**base), external_key="F-TEST1", gate_status="passed")


class TestPoster:
    def test_inline_comment_shape(self) -> None:
        body = format_inline_comment(_gated())
        assert body.startswith("🟠 **High** · `security` · **SQL injection in query()**")
        assert "**Why it matters:** User input" in body
        assert "cur.execute(f'SELECT {user_input}')" in body
        assert "`F-TEST1`" in body

    def test_inline_comment_sanitized(self) -> None:
        body = format_inline_comment(_gated(description='Bug <img src="http://x"> @admin was here'))
        assert "<img" not in body and "http" not in body
        assert not re.search(r"@[A-Za-z0-9]", body)

    def test_summary_clean_and_noisy_pr(self) -> None:
        summary = format_summary(
            postable=[_gated()],
            rejected_count=2,
            truncated=False,
            skipped=[("package-lock.json", "lockfile")],
            injection_flag=True,
            model_summary="Found one injection issue.",
            prompt_version="v1",
            model_id="test-model",
        )
        assert "1 high" in summary
        assert "rejected or" in summary
        assert "lockfiles/vendored" in summary
        assert "Instruction-like content" in summary
        assert "reviewer prompt v1" in summary

    def test_summary_no_findings(self) -> None:
        summary = format_summary(
            postable=[],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v1",
            model_id="m",
        )
        assert summary == "✅ Ido found nothing worth your time in this PR."

    def test_post_review_via_fake(self) -> None:
        fake = FakeGitHubClient()
        outcome = post_review(
            fake,
            repo_full_name="o/r",
            pr_number=1,
            summary="s",
            inline=[("a.py", 3, "body")],
        )
        assert outcome.posted is True
        assert outcome.review_id == 42424242
        assert fake.calls[0]["op"] == "post_review"
        assert fake.calls[0]["comments"] == [{"path": "a.py", "line": 3, "body": "body"}]


class TestAllowlistV2:
    def test_table_flattened(self) -> None:
        import re

        out = sanitize_comment("| a | b |\n|---|---|\n| 1 | 2 |")
        # no UNescaped pipes left → GitHub cannot render it as a table
        assert not re.search(r"(?<!\\)\|", out)
        assert "a" in out

    def test_html_comments_stripped(self) -> None:
        out = sanitize_comment("visible <!-- hidden payload --> text")
        assert "hidden" not in out
        assert "visible" in out

    def test_fence_content_preserved(self) -> None:
        code = "```python\nfor i in range(0, n + 1):\n    pass\n```"
        assert sanitize_comment(code) == code

    def test_html_inside_fence_still_visible_as_text(self) -> None:
        # fences are kept verbatim by design (code review needs exactness);
        # GitHub renders fenced content as code, not HTML — acceptable
        out = sanitize_comment("```\n<div>x</div>\n```")
        assert "<div>" in out

    def test_control_chars_removed(self) -> None:
        out = sanitize_comment("ok\x00\x07done")
        assert out == "okdone"

    def test_leading_markup_flattened_on_plain_lines(self) -> None:
        out = sanitize_comment("#heading without space")
        assert not out.startswith("#")  # not a valid heading → flattened
        assert "heading without space" in out
