"""Regressions found while integrating #43 (sanitizer v3 + render guard) with the
demo-day branches (#40 layout, #38 proofs, #41 moneyguard, #39 prodfix).

- ``str.splitlines`` also breaks on U+2028, U+2029, U+0085 and \\x1c-\\x1e;
  CommonMark breaks lines on "\\n" only. A fence tracker using splitlines
  saw a "~~~" after a U+2028 as an opener, closed a cut code block with "~~~"
  instead of its own backtick fence, and the rest of the comment (the layout's
  <details> block) rendered inside a code block (fence fuzz seed 37).
- ``format_summary`` returns a ``Guarded`` body carrying its blob links; any
  later string concatenation (teaching mode's summary note) dropped them, so
  the client's re-check fell back to a plain-text summary.
"""

from __future__ import annotations

from ido.github import render_guard
from ido.github.render_guard import Guarded, check
from ido.github.sanitize import (
    _open_fence,
    first_code_block,
    layout_details_open,
    open_fence,
    sanitize_comment,
)
from ido.review.poster import blob_url, format_summary
from tests.unit.test_sanitize_fence_hotfix import _finding

SEP = " "


class TestNewlinesAreCommonMarks:
    def test_open_fence_ignores_unicode_line_separators(self) -> None:
        text = f"`````\ncode{SEP}~~~\nmore"
        assert _open_fence(text) == "`````" and open_fence(text) == "`````"

    def test_cut_through_a_fence_is_closed_with_its_own_marker(self) -> None:
        body = "\n".join(f"line {i}{SEP}~~~ x" for i in range(80))
        out = sanitize_comment(f"intro\n````\n{body}\n````\nafter", max_chars=300)
        assert len(out) <= 300
        assert open_fence(out) is None
        assert out.endswith("\n```")  # re-fenced with our own backtick fence, not "~~~"
        assert check(out + "\n\n<details>\n<summary>x</summary>\n\n</details>") == []

    def test_first_code_block_and_details_count_split_on_newline_only(self) -> None:
        prose, code, _ = first_code_block(f"a\n```\nx{SEP}```\ny\n```\nb")
        assert code == f"x{SEP}```\ny" and prose == "a\nb"
        assert layout_details_open(f"<details>\nx{SEP}</details>") == 1


class TestSummaryLinksStayTrusted:
    def _summary(self) -> str:
        return format_summary(
            postable=[_finding()],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v",
            model_id="m",
            repo_full_name="o/r",
            head_sha="abc123",
        )

    def test_summary_carries_its_blob_links(self) -> None:
        before = render_guard.fallback_counts()
        out = self._summary()
        url = blob_url("o/r", "abc123", "a.py", 1, 1)
        assert isinstance(out, Guarded) and url in out.trusted_links
        assert f"]({url})" in out
        assert render_guard.guard(out) == out  # the client's re-check
        assert render_guard.fallback_counts() == before

    def test_teaching_summary_note_keeps_the_links(self) -> None:
        from types import SimpleNamespace

        from ido.teaching.config import TeachingConfig
        from ido.teaching.review import finish_summary

        before = render_guard.fallback_counts()
        cfg = SimpleNamespace(teaching=TeachingConfig())
        out = finish_summary(cfg, self._summary(), [_finding()])  # type: ignore[arg-type]
        assert isinstance(out, Guarded) and "Teaching mode" in out
        assert render_guard.guard(out) == out
        assert render_guard.fallback_counts() == before

    def test_an_untrusted_link_in_the_summary_still_falls_back(self) -> None:
        out = format_summary(
            postable=[],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v",
            model_id="m",
            degraded_note="x",
        )
        guarded = render_guard.guard(out + " [a](https://evil.example)")
        assert guarded.startswith(render_guard.PLAIN_NOTE) and check(guarded) == []
