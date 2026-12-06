"""Hotfix: the sanitizer matches fences with CommonMark's rules.

A line that starts with a code span ("```x``` is the API") is not a fence
opener, and a closer has only spaces after it. Otherwise the sanitizer keeps
model text verbatim as "code" that GitHub renders as live markdown.
Rendered with markdown-it-py (CommonMark), the parser GitHub's is built on.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterator

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ido.github.sanitize import sanitize_comment
from ido.llm.schema import FindingDraft
from ido.review.poster import format_inline_comment, format_summary
from ido.verify.gate import GatedFinding

PAYLOAD = "```x``` is the API\n<img src=https://evil.example/p.png> @victim\n```"
_MD = MarkdownIt("commonmark")


def _walk(tokens: list[Token]) -> Iterator[Token]:
    for t in tokens:
        yield t
        yield from _walk(t.children or [])


def _live(body: str) -> list[str]:
    """Live HTML, links, @mentions, #refs or bare URLs outside code, as GitHub would render."""
    found = []
    for t in _walk(_MD.parse(body)):
        if t.type in ("link_open", "image"):
            found.append(f"{t.type}: {t.attrs}")
        # model HTML only: Ido's own layout may write <details> / <summary>
        elif t.type in ("html_inline", "html_block") and re.search(
            r"<(?!/?(details|summary)\b)", t.content
        ):
            found.append(f"{t.type}: {t.content}")
        elif t.type == "text" and re.search(r"@victim|#\d|https?://|www\.", t.content):
            found.append(f"text: {t.content}")
    return found


def _finding(**fields: str) -> GatedFinding:
    kw: dict[str, str] = {"title": "SQL injection here", "description": "d", "suggested_fix": ""}
    kw.update(fields)
    draft = FindingDraft(
        file_path="a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        evidence=["x"],
        confidence=0.9,
        **kw,
    )
    return GatedFinding(draft=draft, external_key="F-1", gate_status="passed", verifier={})


def _summary(model_summary: str = "", still_open_title: str = "t") -> str:
    return format_summary(
        postable=[_finding()],
        rejected_count=0,
        truncated=False,
        skipped=[],
        injection_flag=False,
        model_summary=model_summary,
        prompt_version="v",
        model_id="m",
        still_open=[("F-9", "a.py", 3, still_open_title)],
    )


class TestProbePayload:
    def test_code_span_line_is_not_a_fence_opener(self) -> None:
        out = sanitize_comment(PAYLOAD)
        assert "<img" not in out
        assert "@victim" not in out
        assert _live(out) == []

    def test_description(self) -> None:
        assert _live(format_inline_comment(_finding(description=PAYLOAD))) == []

    def test_suggested_fix(self) -> None:
        assert _live(format_inline_comment(_finding(suggested_fix=PAYLOAD))) == []

    def test_title_in_summary(self) -> None:
        assert _live(_summary(still_open_title=PAYLOAD)) == []

    def test_model_summary(self) -> None:
        assert _live(_summary(model_summary=PAYLOAD)) == []


class TestCommonMarkFences:
    def test_real_fence_still_kept_verbatim(self) -> None:
        code = "```python\nx = '<b>'\n```"
        assert sanitize_comment(code) == code

    def test_closer_needs_only_spaces_after_it(self) -> None:
        # "```py" inside a block does not close it; the "```" after it does
        text = "```\na\n```py\n<b>still code</b>\n```\n<img src=https://evil.example/p.png>"
        out = sanitize_comment(text)
        assert "<b>still code</b>" in out
        assert "<img" not in out
        assert _live(out) == []

    def test_closer_at_least_as_long_and_same_char(self) -> None:
        text = "````\n```\n~~~\n<b>code</b>\n````\n<img src=x>"
        out = sanitize_comment(text)
        assert "<b>code</b>" in out
        assert "<img" not in out

    def test_tilde_fence(self) -> None:
        text = "~~~ `info` may hold backticks\n```\n~~~\n<img src=https://evil.example/p.png>\n```"
        out = sanitize_comment(text)
        assert "<img" not in out
        assert _live(out) == []

    def test_indented_opener_kept_at_column_zero(self) -> None:
        # under a list item, "  ```" would open inside the item and close with it
        out = sanitize_comment("- item\n  ```\n<b>x</b>\n  ```")
        assert out == "- item\n```\n<b>x</b>\n```"
        assert _live(out) == []

    def test_one_space_opener_is_a_fence(self) -> None:
        out = sanitize_comment(" ```\n```\n<img src=https://evil.example/p.png>\n```")
        assert "<img" not in out
        assert _live(out) == []

    def test_stray_opener_on_a_text_line_is_escaped(self) -> None:
        # an unterminated fence, and openers made by stripping HTML: none may
        # pair with the next real fence and turn its body live
        for text in ("```\n<b>x</b>", "<b>```</b>", "<i>~~~</i>", "    ```"):
            out = sanitize_comment(text)
            assert _live(out + "\n\n```\n<b>ours</b>\n```") == [], (text, out)

    def test_truncation_closes_a_cut_fence(self) -> None:
        out = sanitize_comment("```\n" + "a\n" * 50 + "```", max_chars=20)
        assert out.endswith("\n```")
        assert _live(out + "\n```\n<b>x</b>\n```") == []


_HOSTILE = [
    "<img src=https://evil.example/p.png>",
    "@victim",
    "https://evil.example/x",
    "<b>x</b>",
]
_PIECES = [
    "```",
    "````",
    "~~~",
    " ```",
    "  ```",
    "   ~~~",
    "    ```",
    "```py",
    "```  ",
    "```x``` is the API",
    "``` a ` b",
    "~~~ `x`",
    "`a` text",
    "text",
    "",
    "- item",
    "> q",
    "1. step",
]


def _gen(rng: random.Random) -> str:
    lines = [rng.choice(_PIECES + _HOSTILE) for _ in range(rng.randint(1, 10))]
    return "\n".join(lines)


@pytest.mark.parametrize("seed", range(200))
def test_seeded_fuzz_sanitized_block_is_safe_wherever_a_line_starts(seed: int) -> None:
    """Sanitized model text never renders live HTML, mentions, refs or links outside code.

    Checked alone, under a list item and a blockquote (the lines before it in
    a comment), and followed by a real fence holding a #ref (a stray opener
    would pair with it and turn its body live). Also in a description and in
    the summary, the fields main places at the start of a line.
    """
    rng = random.Random(seed)
    text = _gen(rng)
    out = sanitize_comment(text)
    tail = "\n\n```\n#12 <b>tail</b> @victim\n```"
    for before in ("", "- item\n", "> q\n", "text\n"):
        assert _live(before + out + tail) == [], (seed, text, out)
    assert _live(format_inline_comment(_finding(description=text or "x"))) == [], (seed, text)
    assert _live(_summary(model_summary=text, still_open_title=_gen(rng))) == [], (seed, text)
