"""Hotfix layout on main's poster: blockquote(), labelled(), one_line() and
teaching withhold_code's CommonMark fences.

#40 replaces main's poster and teaching layout (it has no ``blockquote``);
these tests then skip, and the field fuzz in test_sanitize_fence_hotfix.py
keeps checking the merged layout.
"""

from __future__ import annotations

import pytest

from ido.github.sanitize import labelled, one_line, sanitize_comment
from ido.review import poster
from ido.teaching.comments import WITHHELD_NOTE, withhold_code
from tests.unit.test_sanitize_fence_hotfix import _live

if not hasattr(poster, "blockquote"):
    pytest.skip("main's layout was replaced (#40)", allow_module_level=True)
blockquote = poster.blockquote


class TestLayoutHelpers:
    def test_one_line_collapses_before_sanitizing(self) -> None:
        out = one_line("a\n```\n<b>x</b> @victim #12\n```\nb | c", 200)
        # one line: the fence is gone; what was its body is now one code span
        # (inert, so kept verbatim), and the pipe outside it is escaped
        assert "\n" not in out
        assert out == "a ``` <b>x</b> @victim #12 ``` b \\| c"
        assert _live(f"**t** — {out}") == []
        assert _live(one_line("a\n<b>x</b> @victim #12\nb", 200)) == []

    def test_labelled_inline_for_one_line(self) -> None:
        assert labelled("Suggested fix", "use x") == ["", "**Suggested fix:** use x"]

    def test_labelled_own_paragraph_for_a_block(self) -> None:
        block = sanitize_comment("```\n<b>x</b>\n```")
        assert labelled("Suggested fix", block) == ["", "**Suggested fix**", "", block]

    def test_blockquote_prefixes_every_line(self) -> None:
        out = blockquote("> **Evidence**", ["a", "```\n<b>x</b>\n\n```"])
        # a blank quote line between blocks keeps them separate paragraphs
        assert out == "> **Evidence**\n> a\n>\n> ```\n> <b>x</b>\n>\n> ```"
        assert _live(out) == []


class TestTeachingWithholdCommonMark:
    def test_code_span_line_is_not_a_fence(self) -> None:
        text = "```x``` is the API\nplain"
        assert withhold_code(text).text == text

    def test_closer_with_info_does_not_close(self) -> None:
        out = withhold_code("```\na\n```py\nb\n```\nafter").text
        # the removed block is its own paragraph (blank lines around the note)
        assert out.splitlines() == [WITHHELD_NOTE, "", "after"]

    def test_fence_inside_blockquote(self) -> None:
        out = withhold_code("> q\n> ```\n> code\n> ```\nafter").text
        assert out.splitlines() == ["> q", "", WITHHELD_NOTE, "", "after"]

    def test_empty_fence_is_dropped(self) -> None:
        # dropped, but the fence still ended the paragraph: "a" and "b" stay apart
        assert withhold_code("a\n```\n```\nb").text == "a\n\nb"
