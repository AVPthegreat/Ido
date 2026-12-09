"""Red team (docs/BREAK_REPORT.md): hostile model text through the real comment
layouts (inline comment, teaching comment, review summary) and the render guard.

Seeded fuzz over markdown/HTML injection, @mentions, #refs, links, images,
footnotes, fence tricks, HTML entities, bidi/zero-width/fullwidth unicode and
100 KB outputs. Whatever the model writes, what is posted renders nothing live
but Ido's own layout, stays under GitHub's 65,536-character limit and keeps the
finding (the guard falls back to plain text; it never drops a comment).
"""

from __future__ import annotations

import random

import pytest

from ido.github.render_guard import check
from ido.llm.schema import FindingDraft
from ido.review.poster import format_inline_comment, format_summary
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

ATOMS = [
    "@octocat", "@@x", "＠admin", "a@b.co", "#1", "GH-2", "o/r#3", "http://e.vil", "www.x.io",
    "mailto:a@b", "<img src=x onerror=1>", "<details>", "</details>", "<summary>",
    "<!-- ido-proof -->", "<!--", "-->", "[x](http://e)", "![i](http://e/p.png)", "[^1]",
    "[^1]: @x", "```", "````", "~~~", "`", "``", "\n", "\n\n", "    ", "> ", "- ", "1. ",
    "|a|b|\n|-|-|\n|@x|y|", "‮", "​", " ", "\r", "\t", "\\", "\\@x", "&#64;x",
    "&commat;y", "&#x40;z", "<https://e>", "<a@b.c>", "===", "---", "*", "_", "<", ">", "]",
    "[", "(", ")", ":", "javascript:alert(1)", "[a]: http://e", "[a]", "\u0000", "é",
    "＃1", "@‍x", "x" * 50, "<script>", "</pre>", "<pre>", "fixes #9", "closes GH-1",
]  # fmt: skip


def _text(r: random.Random, n: int) -> str:
    return "".join(r.choice(ATOMS) for _ in range(n))


def _gated(r: random.Random, n: int, **over) -> GatedFinding:
    fields = dict(
        file_path=r.choice(["src/a.py", "src/`x`.py", "a/@b.py", "<x>.py", "docs/#1.md"]),
        line_start=3,
        line_end=4,
        category="security",
        severity="high",
        title=_text(r, 3)[:200],
        description=_text(r, n),
        evidence=[_text(r, max(1, n // 2))],
        suggested_fix=_text(r, n),
        confidence=0.9,
    )
    fields.update(over)
    return GatedFinding(draft=FindingDraft(**fields), external_key="F-TEST1", gate_status="passed")


def _assert_safe(body: str) -> None:
    assert len(body) <= 65_536
    problems = check(body, getattr(body, "trusted_links", ()))
    assert problems == [], problems[:3]
    assert body.strip()


@pytest.mark.parametrize("seed", range(0, 400, 1))
def test_fuzzed_model_text_never_renders_live(seed: int) -> None:
    r = random.Random(seed)
    n = r.choice([5, 20, 80])
    try:
        g = _gated(r, n)
    except ValueError:
        pytest.skip("schema refused the draft")  # the schema itself is a guard
    _assert_safe(format_inline_comment(g))
    _assert_safe(format_inline_comment(g, TeachingConfig()))
    _assert_safe(
        format_summary(
            postable=[g, _gated(r, n)],
            rejected_count=1,
            truncated=False,
            skipped=[("a.py", _text(r, 4))],
            injection_flag=True,
            model_summary=_text(r, n),
            prompt_version="v",
            model_id=_text(r, 2),
        )
    )


def test_a_100kb_model_answer_is_cut_and_stays_safe() -> None:
    """The client trims a 100 KB answer to the contract (ido.llm.client.salvage);
    what comes out of that is laid out and guarded like any other finding."""
    from ido.llm.client import salvage
    from ido.llm.schema import ReviewerOutput

    huge = ("@everyone see http://evil.example #1 <script>x</script> ``` " * 2000)[:100_000]
    raw = {
        "findings": [
            {
                "file_path": "src/a.py",
                "line_start": 3,
                "line_end": 4,
                "category": "security",
                "severity": "high",
                "title": huge,
                "description": huge,
                "evidence": [huge] * 20,
                "suggested_fix": huge,
                "confidence": 0.9,
            }
        ],
        "summary": huge,
    }
    out, dropped = salvage(ReviewerOutput, raw)
    assert out is not None and dropped == 0 and len(out.findings) == 1
    g = GatedFinding(draft=out.findings[0], external_key="F-TEST1", gate_status="passed")
    body = format_inline_comment(g)
    _assert_safe(body)
    assert "F-TEST1" in body  # the finding key survives the cut


def test_the_finding_survives_a_guard_fallback() -> None:
    """A body the guard rejects is replaced by a fenced fallback, not dropped."""
    g = _gated(random.Random(1), 5, description="[^1]\n\n[^1]: @admin http://x")
    body = format_inline_comment(g)
    _assert_safe(body)
    assert "F-TEST1" in body
