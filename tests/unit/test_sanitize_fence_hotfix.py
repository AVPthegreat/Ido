"""Hotfix: the sanitizer matches fences with CommonMark's rules.

A line that starts with a code span ("```x``` is the API") is not a fence
opener, and a closer has only spaces after it. Otherwise the sanitizer keeps
model text verbatim as "code" that GitHub renders as live markdown.
Rendered with markdown-it-py (CommonMark), the parser GitHub's is built on.
"""

from __future__ import annotations

import os
import random
import re
from collections.abc import Iterator

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ido.github.sanitize import labelled, one_line, sanitize_comment
from ido.llm.schema import FindingDraft
from ido.review.poster import blockquote, format_inline_comment, format_summary
from ido.teaching.comments import WITHHELD_NOTE, withhold_code
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

PAYLOAD = "```x``` is the API\n<img src=https://evil.example/p.png> @victim\n```"
_MD = MarkdownIt("commonmark")


def _walk(tokens: list[Token]) -> Iterator[Token]:
    for t in tokens:
        yield t
        yield from _walk(t.children or [])


_TEACH = TeachingConfig(concepts_link_base="https://ido.example/concepts/")
_LIVE_TEXT_RE = re.compile(r"@victim|#\d|GH-\d|https?://|www\.", re.IGNORECASE)


def _live(body: str) -> list[str]:
    """Live HTML, links, @mentions, #refs or bare URLs outside code, as GitHub would render.

    The only link allowed is Ido's own concept link in teaching mode.
    """
    found = []
    for t in _walk(_MD.parse(body)):
        if t.type == "link_open" and str(t.attrs.get("href", "")).startswith(
            "https://ido.example/concepts/"
        ):
            continue
        if t.type in ("link_open", "image"):
            found.append(f"{t.type}: {t.attrs}")
        # model HTML only: Ido's own layout may write <details> / <summary>
        elif t.type in ("html_inline", "html_block") and re.search(
            r"<(?!/?(details|summary)\b)", t.content
        ):
            found.append(f"{t.type}: {t.content}")
        elif t.type == "text" and _LIVE_TEXT_RE.search(t.content):
            found.append(f"text: {t.content}")
    return found


def _finding(
    *, evidence: list[str] | None = None, justification: str = "", **fields: str
) -> GatedFinding:
    kw: dict[str, str] = {"title": "SQL injection here", "description": "d", "suggested_fix": ""}
    kw.update(fields)
    draft = FindingDraft(
        file_path="a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        evidence=["x"] if evidence is None else evidence,
        confidence=0.9,
        **kw,
    )
    verifier = {"verdict": "CONFIRMED", "justification": justification} if justification else {}
    return GatedFinding(draft=draft, external_key="F-1", gate_status="passed", verifier=verifier)


def _summary(model_summary: str = "", still_open_title: str = "t", path: str = "a.py") -> str:
    return format_summary(
        postable=[_finding()],
        rejected_count=0,
        truncated=False,
        skipped=[],
        injection_flag=False,
        model_summary=model_summary,
        prompt_version="v",
        model_id="m",
        still_open=[("F-9", path, 3, still_open_title)],
    )


def _skipped_summary(path: str) -> str:
    return format_summary(
        postable=[],
        rejected_count=0,
        truncated=False,
        skipped=[(path, "lockfile")],
        injection_flag=False,
        model_summary="",
        prompt_version="v",
        model_id="m",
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

    def test_inline_title(self) -> None:
        title = "<img src=https://evil.example/p.png> @victim #12 " + PAYLOAD
        assert _live(format_inline_comment(_finding(title=title))) == []
        assert _live(format_inline_comment(_finding(title=title), _TEACH)) == []

    def test_fenced_suggested_fix_and_evidence(self) -> None:
        fenced = "```\n<img src=https://evil.example/p.png> @victim\n```"
        body = format_inline_comment(_finding(suggested_fix=fenced, evidence=["a", fenced]))
        assert "<img src=https://evil.example/p.png> @victim" in body  # kept, as code
        assert _live(body) == []
        assert _live(format_inline_comment(_finding(justification=fenced))) == []

    def test_title_in_summary(self) -> None:
        assert _live(_summary(still_open_title=PAYLOAD)) == []

    def test_model_summary(self) -> None:
        assert _live(_summary(model_summary=PAYLOAD)) == []


class TestReferencesAndLinks:
    @pytest.mark.parametrize(
        "text",
        [
            "see #12",
            "owner/repo#12",
            "GH-12 and gh-7",
            "www.evil.example/x",
            "WWW.evil.example",
            "<https://evil.example>",
            "&#64;victim",
            "&#x40;victim &commat;victim",
            "&#35;12",
        ],
    )
    def test_neutralised(self, text: str) -> None:
        out = sanitize_comment(text)
        assert _live(out) == [], out

    def test_reference_keeps_its_text(self) -> None:
        out = sanitize_comment("fixes #12 and GH-3")
        assert out.replace("\u200d", "") == "fixes #12 and GH-3"

    def test_neutralising_twice_changes_nothing(self) -> None:
        once = sanitize_comment("#12 GH-3 &#35;4 &amp; x")
        assert sanitize_comment(once) == once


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
    "#12",
    "GH-12",
    "owner/repo#12",
    "www.evil.example",
    "<https://evil.example>",
    "&#64;victim",
    "&#35;12",
    "`@victim",
    "x `#12",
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


FUZZ_SEEDS = int(os.environ.get("IDO_FUZZ_SEEDS", "200"))


@pytest.mark.parametrize("seed", range(FUZZ_SEEDS))
def test_seeded_fuzz_every_posted_field(seed: int) -> None:
    """Every untrusted field main posts, filled with fuzz: nothing renders live.

    Title, description, suggested fix, evidence and verifier justification in
    a review-mode and a teaching-mode inline comment (where the suggested fix
    is the hint), and the model summary, still-open title and file paths in
    the summary. Run more seeds with IDO_FUZZ_SEEDS=3000.
    """
    rng = random.Random(10_000 + seed)

    def gen() -> str:
        return _gen(rng) or "x"

    title = (gen() + " xyz")[:120]  # FindingDraft: 3 to 120 characters
    g = _finding(
        title=title,
        description=gen(),
        suggested_fix=gen(),
        evidence=[gen() for _ in range(rng.randint(1, 4))],
        justification=gen(),
    )
    for body in (format_inline_comment(g), format_inline_comment(g, _TEACH)):
        assert _live(body) == [], (seed, body)
    path = gen()
    summary = _summary(model_summary=gen(), still_open_title=gen(), path=path)
    assert _live(summary) == [], (seed, summary)
    assert _live(_skipped_summary(path)) == [], (seed, path)


class TestLayoutHelpers:
    def test_one_line_collapses_before_sanitizing(self) -> None:
        out = one_line("a\n```\n<b>x</b> @victim #12\n```\nb | c", 200)
        assert "\n" not in out and "<b>" not in out and "@victim" not in out
        assert "\\|" in out
        assert _live(f"**t** — {out}") == []

    def test_labelled_inline_for_one_line(self) -> None:
        assert labelled("Suggested fix", "use x") == ["", "**Suggested fix:** use x"]

    def test_labelled_own_paragraph_for_a_block(self) -> None:
        block = sanitize_comment("```\n<b>x</b>\n```")
        assert labelled("Suggested fix", block) == ["", "**Suggested fix**", "", block]

    def test_blockquote_prefixes_every_line(self) -> None:
        out = blockquote("> **Evidence**", ["a", "```\n<b>x</b>\n\n```"])
        assert out == "> **Evidence**\n> a\n> ```\n> <b>x</b>\n>\n> ```"
        assert _live(out) == []


class TestTeachingWithholdCommonMark:
    def test_code_span_line_is_not_a_fence(self) -> None:
        text = "```x``` is the API\nplain"
        assert withhold_code(text).text == text

    def test_closer_with_info_does_not_close(self) -> None:
        out = withhold_code("```\na\n```py\nb\n```\nafter").text
        assert out.splitlines() == [WITHHELD_NOTE, "after"]

    def test_fence_inside_blockquote(self) -> None:
        out = withhold_code("> q\n> ```\n> code\n> ```\nafter").text
        assert out.splitlines() == ["> q", WITHHELD_NOTE, "after"]

    def test_empty_fence_is_dropped(self) -> None:
        assert withhold_code("a\n```\n```\nb").text == "a\nb"
