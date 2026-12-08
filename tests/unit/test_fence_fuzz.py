"""Seeded property test: no untrusted field can make a comment render live markdown.

Random strings built from markdown atoms (backtick runs, fences, mentions,
references, HTML, links, quotes, control characters) go into every untrusted
field of a finding: path, title, evidence quotes, description, suggested fix
(the hint in teaching mode), verifier text and, in review mode, the proof
(test, command, output). Every comment, in review and in teaching mode, must
stay within the size cap and pass ``assert_safe``: no live HTML, image, link,
mention or cross-reference, and only the layout's own ``<details>`` block.

CI runs IDO_FENCE_FUZZ_SEEDS seeds (default 300); run more locally with
``IDO_FENCE_FUZZ_SEEDS=3000 uv run pytest tests/unit/test_fence_fuzz.py``.

The two named regressions below are the leaks this test found (PR #40):
a line starting with a code span taken for a fence by ``withhold_code``,
and a ``sanitize_comment`` cut that ended exactly on a fence's closing line.
"""

from __future__ import annotations

import os
import random

import pytest

from ido.github.sanitize import (
    MAX_BACKTICK_RUN,
    _closes,
    _match_open,
    longest_backtick_run,
    open_fence,
    sanitize_comment,
)
from ido.llm.schema import FindingDraft
from ido.review.poster import MAX_COMMENT_CHARS, Proof, format_inline_comment
from ido.teaching.comments import WITHHELD_NOTE, teaching_text, withhold_code
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding
from tests.unit.test_render_properties import assert_safe

SEEDS = int(os.environ.get("IDO_FENCE_FUZZ_SEEDS", "300"))
CONCEPTS = "https://ido.example/#/concepts/"
LAYOUT_SUMMARIES = ("<summary>Verifier and details</summary>", "<summary>Test, verifier")
ATOMS = [
    "`", "``", "```", "`" * 16, "`" * 17, "`" * 40, "`" * 300, "~~~", "\\", "\\`",
    " ", "\n", "\r", " ", "\x85", "\t", "@victim", " @victim ", "#12", "GH-5",
    "<img src=x>", "<details>", "\n<details>\n", "\n</details>\n", "</details>",
    "http://e.x", "www.e.x", "&#64;v", "[a](http://e.x)", "    ", "> ", "- ", "|",
    "---", "×", "a" * 50, "x = y", "<", "<http://e.x>",
]  # fmt: skip


def _rnd(r: random.Random, n: int) -> str:
    return "".join(r.choice(ATOMS) for _ in range(r.randint(0, n)))


def _finding(r: random.Random) -> GatedFinding:
    d = FindingDraft(
        file_path="src/a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        title="SQL injection here",
        description="d",
        evidence=["x"],
        suggested_fix="",
        confidence=0.9,
    )
    update: dict[str, object] = {
        "file_path": _rnd(r, 60) or "a",
        "title": _rnd(r, 40) or "abc",
        "description": _rnd(r, 200) or "d",
        "evidence": [_rnd(r, 120) for _ in range(r.randint(0, 6))],
    }
    k = r.random()
    if k < 0.3:
        update["suggested_fix"] = (
            _rnd(r, 80) + "\n```suggestion\n" + _rnd(r, 80) + "\n```\n" + _rnd(r, 20)
        )
    elif k < 0.6:
        update["suggested_fix"] = _rnd(r, 150)
    # model_copy skips validation: the renderer must be safe whatever reaches it
    g = GatedFinding(
        draft=d.model_copy(update=update),
        external_key="F-1",
        gate_status="passed",
        verifier={"verdict": "CONFIRMED"},
    )
    if r.random() < 0.5:
        g.verifier["justification"] = _rnd(r, 100)
    return g


def _proof(r: random.Random) -> Proof | None:
    if r.random() >= 0.3:
        return None
    return Proof(failed=True, test_code=_rnd(r, 60), command=_rnd(r, 30), output=_rnd(r, 60))


def _check_review(g: GatedFinding, proof: Proof | None) -> None:
    body = format_inline_comment(g, proof=proof)
    assert len(body) <= MAX_COMMENT_CHARS, len(body)
    # the layout's <details> block, unless the cap cut the comment before it
    has_details = any(s in body for s in LAYOUT_SUMMARIES)
    assert has_details or "*(truncated)*" in body, body
    assert_safe(body, details=int(has_details), link_ok=lambda h: False)


def _check_teaching(g: GatedFinding) -> None:
    body = format_inline_comment(g, TeachingConfig(concepts_link_base=CONCEPTS))
    assert len(body) <= MAX_COMMENT_CHARS, len(body)
    assert_safe(body, details=0, link_ok=lambda h: h.startswith(CONCEPTS))


def _run(check: str) -> list[str]:
    failures: list[str] = []
    for seed in range(SEEDS):
        r = random.Random(seed)
        g = _finding(r)
        try:
            if check == "review":
                _check_review(g, _proof(r))
            elif check == "teaching":
                _check_teaching(g)
            else:  # a model-written PR summary in teaching mode
                text = teaching_text(_rnd(r, 300), max_chars=r.choice([80, 300, 1000]))[0]
                assert_safe(text, details=0, link_ok=lambda h: False)
        except AssertionError as e:
            failures.append(f"seed {seed}: {str(e)[:400]}")
    return failures


@pytest.mark.parametrize("check", ["review", "teaching", "teaching_summary"])
def test_no_untrusted_field_renders_live(check: str) -> None:
    failures = _run(check)
    assert not failures, f"{len(failures)}/{SEEDS} seeds leak:\n" + "\n".join(failures[:5])


# --- the two leaks this test found --------------------------------------------------

HOSTILE = "<img src=https://evil.example/p.png> @victim #12 GH-3"


def _with(**fields: object) -> GatedFinding:
    d = FindingDraft(
        file_path="a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        title="SQL injection here",
        description="d",
        evidence=["x"],
        suggested_fix="",
        confidence=0.9,
    )
    return GatedFinding(
        draft=d.model_copy(update=fields),
        external_key="F-1",
        gate_status="passed",
        verifier={"verdict": "CONFIRMED"},
    )


CODE_SPAN_LINE = f"```x``` is the API\nsee below\n```\n{HOSTILE}\n```"


@pytest.mark.parametrize("field", ["description", "suggested_fix"])
def test_code_span_line_is_not_a_fence_in_teaching_mode(field: str) -> None:
    body = format_inline_comment(_with(**{field: CODE_SPAN_LINE}), TeachingConfig())
    assert_safe(body, details=0, link_ok=lambda h: False)
    assert "evil.example" not in body  # the code block was withheld whole


def test_code_span_line_in_verifier_and_summary() -> None:
    g = _with()
    g.verifier["justification"] = CODE_SPAN_LINE
    assert_safe(format_inline_comment(g, TeachingConfig()), details=0, link_ok=lambda h: False)
    text, removed = teaching_text(CODE_SPAN_LINE)
    assert removed >= 1 and "evil.example" not in text


def test_withhold_code_follows_commonmark_fences() -> None:
    # a line starting with a code span opens nothing
    assert withhold_code("```x``` is the API").text == "```x``` is the API"
    # a closer with text after it closes nothing: the block runs on (the note
    # is its own paragraph: #43 keeps the text around a removed block apart)
    out = withhold_code("```\ncode\n``` not a closer\nmore code\n```\nafter")
    assert out.removed_blocks == 1 and out.text == f"{WITHHELD_NOTE}\n\nafter"
    # a tilde fence's info string may hold backticks
    assert withhold_code("~~~ `x`\ncode\n~~~").text == WITHHELD_NOTE
    # blockquoted fences are still removed
    assert withhold_code("> ```\n> code\n> ```\nafter").text == f"{WITHHELD_NOTE}\n\nafter"
    assert withhold_code("> > ~~~py\n> > code\n> > ~~~").removed_blocks == 1


def test_truncate_ending_on_a_closing_fence_keeps_it() -> None:
    text = "```\n" + "x" * 50 + "\n```\n   more text after the block"
    cut = sanitize_comment(text, max_chars=len("```\n" + "x" * 50 + "\n```") + 2)
    assert open_fence(cut) is None
    assert cut.split("\n")[2] == "```" and cut.endswith("…")


def test_truncated_description_cannot_open_the_fix_fence() -> None:
    desc = "```\n" + "x" * 588 + "\n```\n   more text after the block"
    fix = f"Do this:\n```\n{HOSTILE}\n```"
    body = format_inline_comment(_with(file_path="Makefile", description=desc, suggested_fix=fix))
    assert_safe(body, details=1, link_ok=lambda h: False)


def test_layout_fences_are_longer_than_any_untrusted_run() -> None:
    g = _with(
        description="```\nmodel code\n```",
        suggested_fix="````py\nfixed()\n````",
        evidence=["a ``` b"],
    )
    proof = Proof(failed=True, test_code="t", command="c", output="`````")
    lines = format_inline_comment(g, proof=proof).split("\n")
    layout = {"``````", "``````py", "``````python", "``````bash"}  # 6 = longest run + 1
    fences = [ln for ln in lines if _match_open(ln) or _closes(ln, "```")]
    assert sum(ln in layout for ln in fences) == 2 * 5  # evidence, fix, test, run, output
    assert all(ln in layout or len(ln) - len(ln.lstrip("`")) < 6 for ln in fences)


def test_plain_comment_keeps_three_tick_fences() -> None:
    lines = format_inline_comment(_with(evidence=["q = x"])).split("\n")
    assert "```python" in lines and "````python" not in lines


def test_joined_backtick_runs_cannot_inflate_layout_fences() -> None:
    # removing the tags joins the runs; unshortened, every layout fence would
    # be hundreds of backticks long and push the rest of the comment out
    joined = ("`" * 16 + "<b>") * 60
    g = _with(title=joined, description=joined, suggested_fix=joined + "\n```\nx\n```")
    g.verifier["justification"] = joined
    body = format_inline_comment(g, proof=Proof(failed=True, test_code="t", output=joined))
    assert longest_backtick_run(body) <= MAX_BACKTICK_RUN + 2
    assert "*(truncated)*" not in body
    assert_safe(body, details=1, link_ok=lambda h: False)
