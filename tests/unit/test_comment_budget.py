"""Comments are built to fit and never hard-sliced (PR #40, review of 9786a0d..HEAD).

The bug: a teaching comment put raw evidence quotes into inline code spans
whose backtick fence grew with the quote (300 backticks: a 301-character
fence), then cut the body with ``body[:4000]``. The cut left the last span
open, so ``@victim`` and ``<img>`` after it rendered live. Now:

- runs of more than 16 backticks in quotes and paths are shortened (both modes);
- the teaching comment shortens, then drops, quotes (and shortens the file
  label) to fit its length budget;
- the last-resort cut (``_cap``) drops the partial line and closes the fence
  and the ``<details>`` blocks the layout itself opened, counted as layout
  lines outside code, so a quoted ``</details>`` does not count.

Every check renders with a CommonMark parser (``assert_safe`` from
test_render_properties).
"""

from __future__ import annotations

import random

import pytest

from ido.github.sanitize import (
    MAX_BACKTICK_RUN,
    MAX_COMMENT_CHARS,
    fence,
    layout_details_open,
    shorten_backtick_runs,
)
from ido.llm.schema import FindingDraft
from ido.review.poster import TRUNCATED_NOTE, Proof, _cap, format_inline_comment
from ido.teaching.comments import MIN_QUOTE_CHARS, teaching_evidence
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding
from tests.unit.test_render_properties import _MD, PAYLOAD, assert_safe

CONCEPTS = "https://ido.example/#/concepts/"


def _concept_link(href: str) -> bool:
    return href.startswith(CONCEPTS)


def _finding(**update: object) -> GatedFinding:
    base = FindingDraft(
        file_path="src/a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        title="SQL injection: query built from input",
        description="d",
        evidence=["cur.execute(q)"],
        suggested_fix="",
        confidence=0.9,
    )
    # model_copy skips validation: the renderer must be safe whatever reaches it
    d = base.model_copy(update=update)
    return GatedFinding(
        draft=d, external_key="F-1", gate_status="passed", verifier={"verdict": "CONFIRMED"}
    )


def _longest_run(text: str) -> int:
    import re

    return max((len(m) for m in re.findall(r"`+", text)), default=0)


# --- the reported input ------------------------------------------------------------------


@pytest.mark.parametrize("k", [255, 258, 262])
@pytest.mark.parametrize("payload", [" @victim <img src=x> ", PAYLOAD])
def test_reported_input_renders_safe(k: int, payload: str) -> None:
    quote = ("`" * k + payload)[:300]
    g = _finding(file_path="a" + "`" * 190 + ".py", title="X" * 110, evidence=[quote] * 4)
    body = format_inline_comment(g, TeachingConfig(concepts_link_base=CONCEPTS))
    assert len(body) <= MAX_COMMENT_CHARS
    assert TRUNCATED_NOTE not in body  # it fits, nothing was cut
    assert _longest_run(body) <= MAX_BACKTICK_RUN + 1
    assert "`×190" in body and f"`×{k}" in body
    assert_safe(body, details=0, link_ok=_concept_link)
    # all four quotes are there, each in its own closed code span
    spans = [t for t in _walk_inline(body) if t.type == "code_inline" and f"`×{k}" in t.content]
    assert len(spans) == 4


def _walk_inline(body: str):  # type: ignore[no-untyped-def]
    for t in _MD.parse(body):
        yield t
        yield from t.children or []


# --- (a) teaching comments are built within the budget ----------------------------------


def _maxed_teaching(quote: str, n: int = 4) -> GatedFinding:
    words = "Because the value comes from the request it reaches the query unchanged. "
    g = _finding(
        title="Injection: " + "query built from user input " * 8,
        description=(words * 40)[:1500],
        suggested_fix=("Which API keeps data apart from the query text? " * 20)[:600],
        file_path="pkg/" + "deep/" * 60 + "module.py",
        evidence=[quote] * n,
    )
    g.verifier["justification"] = ("The input is not escaped anywhere on the path. " * 10)[:400]
    return g


@pytest.mark.parametrize("quote", ["x = " + "a" * 296, "`" * 300, ("`" * 40 + PAYLOAD) * 3])
def test_every_field_at_its_maximum_still_fits_without_a_cut(quote: str) -> None:
    body = format_inline_comment(
        _maxed_teaching(quote), TeachingConfig(concepts_link_base=CONCEPTS)
    )
    assert len(body) <= MAX_COMMENT_CHARS
    assert TRUNCATED_NOTE not in body
    assert "*F-1 · verified: G0 + G2 CONFIRMED*" in body  # the end of the layout survived
    assert_safe(body, details=0, link_ok=_concept_link)
    assert "> - `" in body  # at least one quote kept


def test_teaching_evidence_stays_within_its_budget() -> None:
    g = _finding(file_path="p/" * 200 + "x.py", evidence=["y = " + "b" * 296] * 4)
    full = teaching_evidence(g, 10_000)
    assert full[1].count("\n> - ") == 4 and "…" not in full[1].split("\n>\n")[1]
    for budget in (0, 10, 60, 120, 200, 400, 700, 1000, 1400):
        lines = teaching_evidence(g, budget)
        text = "\n".join(lines)
        assert len(text) <= max(budget, len("\n".join(teaching_evidence(g, 0)))), budget
        assert_safe(text, details=0, link_ok=lambda h: False)
        for item in text.split("\n")[3:]:  # each kept quote: whole or ending in "…"
            assert item.startswith("> - `")
            assert "b" * 296 in item or "…" in item
    # too small for a quote: just the location, shortened from the start
    assert teaching_evidence(g, 0)[1].startswith("**Where:** `…")


def test_quote_shortened_not_below_the_minimum() -> None:
    g = _finding(evidence=["z" * 300])
    room_for_short = len("> **Where** · `src/a.py:1`\n>") + 1 + 1 + len("> - ``") + 30
    text = "\n".join(teaching_evidence(g, room_for_short))
    item = text.split("\n")[-1]
    assert item.endswith("…`")
    assert len(item.strip("> -`")) >= MIN_QUOTE_CHARS - 1


# --- (c) long backtick runs, both modes --------------------------------------------------


def test_shorten_backtick_runs() -> None:
    assert shorten_backtick_runs("a" + "`" * 16 + "b") == "a" + "`" * 16 + "b"
    assert shorten_backtick_runs("a" + "`" * 17 + "b" + "`" * 300) == "a`×17b`×300"
    assert shorten_backtick_runs("no ticks") == "no ticks"


@pytest.mark.parametrize("teaching", [None, TeachingConfig()], ids=["review", "teaching"])
def test_long_runs_never_reach_the_layout(teaching: TeachingConfig | None) -> None:
    g = _finding(file_path="a" + "`" * 300 + ".py", evidence=["`" * 300 + " @victim"] * 4)
    body = format_inline_comment(g, teaching)
    assert _longest_run(body) <= MAX_BACKTICK_RUN + 1
    assert len(body) < 1500  # 4 quotes of 300 backticks no longer cost 4 x 600 characters
    assert_safe(body, details=0 if teaching else 1, link_ok=lambda h: False)


# --- (b) the last-resort cut ------------------------------------------------------------


def test_cap_drops_the_partial_line_and_closes_the_fence() -> None:
    text = "intro\n" + "\n".join(fence("@victim <img src=x>\n" * 400))
    out = _cap(text, 1000)
    assert len(out) <= 1000
    assert out.endswith(TRUNCATED_NOTE)
    assert_safe(out, details=0, link_ok=lambda h: False)
    assert all(
        line in text.splitlines() or not line or line == TRUNCATED_NOTE for line in out.splitlines()
    )  # whole lines only


def test_cap_with_a_long_fence_marker_stays_within_the_limit() -> None:
    body = "`" * 300 + "\n@victim\n" * 300  # fence() needs a 301-backtick marker
    out = _cap("\n".join(["<details>", "<summary>x</summary>", "", *fence(body)]), 900)
    assert len(out) <= 900
    assert_safe(out, details=1, link_ok=lambda h: False)


def test_cap_never_slices_mid_line() -> None:
    out = _cap("x" * 5000, 4000)
    assert out == TRUNCATED_NOTE


# --- 2. <details> counted as layout lines only -------------------------------------------


def test_layout_details_open_ignores_quoted_and_fenced_text() -> None:
    assert layout_details_open("<details>\n<summary>s</summary>\nx") == 1
    assert layout_details_open("<details>\n```\n</details>\n```\n") == 1
    assert layout_details_open("<details>\na </details> b\n> - `</details>`") == 1
    assert layout_details_open("<details>\n\n</details>") == 0
    assert layout_details_open("</details>\n<details>") == 1


def test_truncated_comment_with_a_quoted_details_close_renders_balanced() -> None:
    g = _finding(evidence=["</details>", "<details>", "x </details> y"])
    proof = Proof(failed=True, test_code="assert f() == 1  # @victim\n" * 400)
    body = format_inline_comment(g, proof=proof)
    assert TRUNCATED_NOTE in body and len(body) <= MAX_COMMENT_CHARS
    assert_safe(body, details=1, link_ok=lambda h: False)
    # the cut closes the details block; the finding-key footer stays last (#44 review)
    assert body.rstrip().endswith("</details>\n\n`F-1` · verified: G0 + G2 CONFIRMED")


# --- (d) property test: random hostile quotes, paths and titles, both modes ---------------

_PIECES = [
    "@victim",
    "@org/team",
    "#12",
    "owner/repo#34",
    "GH-5",
    "<img src=x>",
    "<b>",
    "</details>",
    "<details>",
    "[click](https://evil.example)",
    "![x](https://evil.example/p.png)",
    "https://evil.example",
    "www.evil.example",
    "&#64;ent",
    "&#35;9",
    "~~~",
    "> ",
    "- ",
    "    ",
    "\n",
    "\n\n",
    "===",
    "---",
    "|",
    "\\",
    "*",
    "_",
    "x",
    "word ",
    "é",
    "\t",
]


def _hostile(rng: random.Random, max_len: int) -> str:
    out: list[str] = []
    while sum(map(len, out)) < rng.randint(0, max_len):
        r = rng.random()
        if r < 0.3:
            out.append("`" * rng.choice([1, 2, 3, 15, 16, 17, 40, 190, 262, 301]))
        elif r < 0.4:
            out.append(PAYLOAD)
        else:
            out.append(rng.choice(_PIECES))
    return "".join(out)[:max_len]


@pytest.mark.parametrize("seed", range(150))
def test_random_hostile_inputs_render_safe(seed: int) -> None:
    rng = random.Random(seed)
    g = _finding(
        file_path=_hostile(rng, 400) or "a.py",
        title=_hostile(rng, 300),
        description=_hostile(rng, 1500),
        suggested_fix=_hostile(rng, 900),
        evidence=[_hostile(rng, 400) for _ in range(rng.randint(0, 6))],
    )
    if rng.random() < 0.5:
        g.verifier["justification"] = _hostile(rng, 500)
    teaching = seed % 2 == 0
    proof = Proof(failed=True, test_code=_hostile(rng, 3000)) if rng.random() < 0.3 else None
    if teaching:
        body = format_inline_comment(g, TeachingConfig(concepts_link_base=CONCEPTS))
    else:
        body = format_inline_comment(g, proof=proof)
    assert len(body) <= MAX_COMMENT_CHARS
    assert_safe(body, details=0 if teaching else 1, link_ok=_concept_link)


# --- found by the property test above ---------------------------------------------------


def test_cap_inline_pairs_backticks_like_commonmark() -> None:
    """A regex pairing (`(`+)(.+?)\\1`) split a long run into small "spans",
    removed them, and text that was inside a real span became live."""
    from ido.teaching.comments import teaching_text

    # CommonMark: one span, "`" ... "`" (the run of 5 inside pairs with nothing);
    # the regex closed it at the run of 5 and left "#12" / "@victim" live
    for text in ("`#12`````x`", "`@victim`````x`"):
        out, _ = teaching_text(text)
        assert out == text  # one short span: kept as it is
        assert_safe(out, details=0, link_ok=lambda h: False)


def test_cap_inline_leaves_fence_lines_alone() -> None:
    from ido.teaching.comments import format_teaching_comment

    g = _finding(title="```GH-5\n```")
    body = format_teaching_comment(g, TeachingConfig())
    assert_safe(body, details=0, link_ok=lambda h: False)


def test_indented_tilde_line_never_becomes_a_fence() -> None:
    """ "    ~~~x" is not a fence, but the block is stripped afterwards."""
    from ido.github.sanitize import sanitize_comment

    out = sanitize_comment("    ~~~`x - @victim\nafter </details> #12")
    assert out.startswith("\\~~~")
    assert_safe(f"<details>\n\n{out}\n\n</details>", details=1, link_ok=lambda h: False)


def test_a_bare_www_is_stripped() -> None:
    from ido.github.sanitize import one_line

    assert "www." not in one_line("see www.", 100)
