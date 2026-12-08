"""Property-style rendering test: every untrusted field, every hostile shape.

Each field a model, a PR or a static tool can influence is filled, one at a
time, with inputs that try to break out of the layout: a fence at the very
start (the bug in PR #40 round 2: ``**Verifier:** ```...``), a fence and
nothing else, tilde / long / indented / unterminated fences, multi-line
markdown, HTML entities, cross-references. The rendered body is then parsed
with a real CommonMark parser (markdown-it-py, tables on) and checked
structurally, not with string matching:

- no live HTML except our own ``<details>`` / ``<summary>`` lines;
- no image, and no link except the ones Ido builds (blob links, concept link);
- no text outside code that GitHub would turn into a mention, an issue/PR
  cross-reference or a bare-URL link;
- ``<details>`` opens and closes exactly as often as the layout does, as live
  HTML (never swallowed by a code block).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ido.fixes.worker import (
    _checks_line,
    format_no_fix_comment,
    format_preview_comment,
    format_validation_failed_comment,
    validate_patch,
)
from ido.github.sanitize import ZWJ, fence, labelled, one_line, sanitize_comment
from ido.llm.schema import FindingDraft
from ido.review.poster import Proof, Receipt, format_inline_comment, format_summary
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

PAYLOAD = (
    '<img src="https://evil.example/x.png"> @victim [click](https://evil.example) '
    "owner/repo#12 #34 GH-56 https://evil.example www.evil.example &#64;ent &#35;78"
)

HOSTILE: dict[str, str] = {
    "fence_leading": f"```\n{PAYLOAD}\n</details>\n```\nafter @victim2 #9",
    "fence_only": f"```\n{PAYLOAD}\n```",
    "fence_only_info": f"```python\n{PAYLOAD}\n</details>\n```",
    "tilde_fence": f"~~~\n{PAYLOAD}\n~~~",
    "long_fence": f"````\n```\n{PAYLOAD}\n```\n````",
    "indented_fence": f"   ```\n{PAYLOAD}\n   ```",
    "unterminated_fence": f"```\n{PAYLOAD}\n</details>",
    "fence_mid_text": f"intro\n```\n{PAYLOAD}\n```\noutro {PAYLOAD}",
    "multi_line": (
        f"line one {PAYLOAD}\n- item {PAYLOAD}\n\n> quote {PAYLOAD}\n"
        f"# heading #12\n</details>\n<details>\n| a | b |\n|---|---|\n| {PAYLOAD} | x |"
    ),
    "single_line": PAYLOAD,
    "backticks": f"`` ` ``\n```\n`x {PAYLOAD}\n`` {PAYLOAD}",
    "html_block": f"<div>\n{PAYLOAD}\n</div>\n</details>",
    "setext": f"title {PAYLOAD}\n===\nmore\n---\n  -- \n\n==",
    "entities": "&#64;victim &commat;victim &#x40;victim &#35;12 &#x23;12 &num;12 &#71;H-1",
}

_ALLOWED_HTML_LINE = re.compile(r"^(?:<details>|</details>|<summary>[^<>]*</summary>)$")
_LIVE_MENTION = re.compile(r"@[A-Za-z0-9]")
_LIVE_REF = re.compile(r"#[0-9]|(?<![A-Za-z0-9_])GH-[0-9]", re.IGNORECASE)
_LIVE_URL = re.compile(r"https?://|www\.", re.IGNORECASE)
_MD = MarkdownIt("commonmark").enable("table")


def _walk(tokens: list[Token]) -> Iterator[Token]:
    for t in tokens:
        yield t
        if t.children:
            yield from _walk(t.children)


def assert_safe(body: str, *, details: int, link_ok: Callable[[str], bool]) -> None:
    opened = closed = 0
    for t in _walk(_MD.parse(body)):
        where = f"{t.type} {t.content!r}\n--- body ---\n{body}"
        if t.type == "html_block":
            for line in t.content.strip().splitlines():
                assert _ALLOWED_HTML_LINE.match(line.strip()), where
                opened += line.strip() == "<details>"
                closed += line.strip() == "</details>"
        elif t.type == "html_inline":
            raise AssertionError(f"live inline HTML: {where}")
        elif t.type == "image":
            raise AssertionError(f"live image: {where}")
        elif t.type == "link_open":
            assert link_ok(str(t.attrs.get("href", ""))), where
        elif t.type == "text":
            assert not _LIVE_MENTION.search(t.content), f"live mention: {where}"
            assert not _LIVE_REF.search(t.content), f"live cross-reference: {where}"
            assert not _LIVE_URL.search(t.content), f"bare URL: {where}"
    assert opened == closed == details, f"<details> {opened}/{closed}, want {details}\n{body}"


def _no_links(href: str) -> bool:
    return False


REPO, SHA = "acme/app", "a" * 40


def _blob_links(href: str) -> bool:
    return href.startswith(f"https://github.com/{REPO}/blob/{SHA}/")


def _gated(field: str = "", value: str = "") -> GatedFinding:
    draft = dict(
        file_path="src/a.py",
        line_start=3,
        line_end=3,
        category="security",
        severity="high",
        title="SQL injection in query()",
        description="User input reaches the query.",
        evidence=["cur.execute(q)"],
        suggested_fix="Use a parameterized query.",
        confidence=0.9,
    )
    # model_copy skips validation: hostile values may exceed the schema's length
    # caps, and the renderer must be safe whatever reaches it
    update: dict = {}
    if field in ("title", "description", "suggested_fix", "file_path"):
        update[field] = value
    if field == "evidence":
        update["evidence"] = [value, value]
    finding = FindingDraft(**draft).model_copy(update=update)
    g = GatedFinding(draft=finding, external_key="F-P1", gate_status="passed")
    g.verifier = {"verdict": "CONFIRMED", "justification": "Checked."}
    if field == "justification":
        g.verifier["justification"] = value
    if field == "corroboration":
        g.verifier["corroboration"] = [value, value]
    if field == "provenance":
        g.provenance = {
            "static": [{"tool": value, "rule_id": value, "cwe": [value]}],
            "agents": [value],
        }
    return g


INLINE_FIELDS = (
    "title",
    "description",
    "suggested_fix",
    "evidence",
    "justification",
    "corroboration",
    "provenance",
    "file_path",
)
PROOF_FIELDS = ("test_code", "command", "output", "language")


@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize("field", INLINE_FIELDS)
def test_inline_comment_every_field(field: str, shape: str) -> None:
    body = format_inline_comment(_gated(field, HOSTILE[shape]))
    assert_safe(body, details=1, link_ok=_no_links)


@pytest.mark.parametrize("shape", sorted(HOSTILE))
def test_inline_comment_suggested_fix_after_prose(shape: str) -> None:
    """The fix's first code block is lifted out; the hostile text is the rest."""
    fix = f"{HOSTILE[shape]}\n```suggestion\nquery(q, params)\n```\n{HOSTILE[shape]}"
    assert_safe(format_inline_comment(_gated("suggested_fix", fix)), details=1, link_ok=_no_links)


@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize("field", PROOF_FIELDS)
def test_inline_comment_proof_fields(field: str, shape: str) -> None:
    kw = {"failed": True, "test_code": "assert f() == 1", field: HOSTILE[shape]}
    body = format_inline_comment(_gated(), proof=Proof(**kw))  # type: ignore[arg-type]
    assert_safe(body, details=1, link_ok=_no_links)


@pytest.mark.parametrize("shape", sorted(HOSTILE))
def test_inline_comment_all_fields_at_once(shape: str) -> None:
    g = _gated()
    v = HOSTILE[shape]
    g.draft = g.draft.model_copy(
        update={
            "file_path": v,
            "title": v,
            "description": v,
            "evidence": [v],
            "suggested_fix": v,
            "confidence": 0.5,
        }
    )
    g.verifier = {"verdict": "PLAUSIBLE", "justification": v, "corroboration": [v]}
    g.soften = True
    proof = Proof(failed=False, test_code=v, command=v, output=v)
    assert_safe(format_inline_comment(g, proof=proof), details=1, link_ok=_no_links)


SUMMARY_FIELDS = (
    "categories_off_note",
    "model_summary",
    "prompt_version",
    "model_id",
    "degraded_note",
    "static_line",
    "scope_note",
    "coverage_note",
)


def _summary(field: str, value: str, *, clean: bool) -> str:
    kw: dict = {
        "postable": [] if clean else [_gated("title", "x" * 3), _gated("file_path", "b|c.py")],
        "rejected_count": 2,
        "truncated": True,
        "skipped": [("vendor/x.js", "vendored")],
        "injection_flag": True,
        "model_summary": "Looks fine.",
        "prompt_version": "v1",
        "model_id": "fake",
        "receipt": Receipt(findings=2, cost_usd=0.01, model="fake", seconds=3),
        "repo_full_name": REPO,
        "head_sha": SHA,
    }
    if field in SUMMARY_FIELDS:
        kw[field] = value
    elif field == "skipped":
        kw["skipped"] = [(value, value)]
    elif field == "still_open":
        kw["still_open"] = [(value, value, 4, value)]
    elif field == "receipt_model":
        kw["receipt"] = Receipt(findings=1, cost_usd=0.0, model=value, seconds=1)
    elif field in ("title", "file_path"):
        kw["postable"] = [_gated(field, value)]
    return format_summary(**kw)


@pytest.mark.parametrize("clean", [True, False], ids=["clean", "findings"])
@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize(
    "field", (*SUMMARY_FIELDS, "skipped", "still_open", "receipt_model", "title", "file_path")
)
def test_summary_every_field(field: str, shape: str, clean: bool) -> None:
    body = _summary(field, HOSTILE[shape], clean=clean)
    # a clean PR has details only when there are caveats; ours always has some
    assert_safe(body, details=1, link_ok=_blob_links)


@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize(
    "field", ("title", "description", "suggested_fix", "evidence", "justification")
)
def test_teaching_comment_every_field(field: str, shape: str) -> None:
    t = TeachingConfig(concepts_link_base="https://ido.example/#/concepts/")
    body = format_inline_comment(_gated(field, HOSTILE[shape]), t)
    assert_safe(body, details=0, link_ok=lambda h: h.startswith("https://ido.example/#/concepts/"))


@pytest.mark.parametrize("shape", sorted(HOSTILE))
def test_sanitize_and_one_line_alone(shape: str) -> None:
    assert_safe(sanitize_comment(HOSTILE[shape]), details=0, link_ok=_no_links)
    line = one_line(HOSTILE[shape], 400)
    assert "\n" not in line
    assert_safe(f"**Label:** {line}", details=0, link_ok=_no_links)


def _headings(body: str) -> list[str]:
    toks = _MD.parse(body)
    return [toks[k + 1].content for k, t in enumerate(toks) if t.type == "heading_open"]


@pytest.mark.parametrize(
    "text",
    ["Title\n===", "Title\n---", "Title\n   ===   ", "a\nb\n-", "===", "---\nx", "x\n|===|"],
)
def test_no_setext_heading_from_model_text(text: str) -> None:
    out = sanitize_comment(text)
    assert _headings(out) == []
    assert _headings(f"Layout line\n{out}") == []  # nor when placed under our own line


def test_setext_escape_keeps_rules_and_lists() -> None:
    assert sanitize_comment("a\n\n---\n\nb") == "a\n\n---\n\nb"  # a rule after a blank
    assert sanitize_comment("- a\n- b") == "- a\n- b"
    assert sanitize_comment("x\n===") == "x\n\\==="


# --- fix worker comments (src/ido/fixes/worker.py) -------------------------------------

FIX_FIELDS = ("fix_key", "finding_key", "title", "patch", "check_name", "skip_detail")


def _preview(field: str, value: str) -> str:
    kw: dict = {
        "fix_key": "FX-12345",
        "finding_key": "F-ABCDE",
        "title": "SQL injection in query()",
        "patch": "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
        "checks": [
            {"check": "patch_size", "result": "pass", "detail": "5 lines"},
            {"check": "syntax_check", "result": "skip", "detail": "no syntax checker"},
        ],
        "ttl_days": 7,
    }
    if field == "check_name":
        kw["checks"] = [{"check": value, "result": r, "detail": value} for r in ("pass", "skip")]
    elif field == "skip_detail":
        kw["checks"] = [{"check": "syntax_check", "result": "skip", "detail": value}]
    else:
        kw[field] = value
    return format_preview_comment(**kw)


@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize("field", FIX_FIELDS)
def test_fix_preview_every_field(field: str, shape: str) -> None:
    body = _preview(field, HOSTILE[shape])
    assert_safe(body, details=0, link_ok=_no_links)
    assert _headings(body) == []
    fences = [t for t in _MD.parse(body) if t.type == "fence"]
    assert [t.info for t in fences] == ["diff"]  # the patch stays one block, nothing more
    if field == "patch":
        assert fences[0].content.rstrip("\n") == HOSTILE[shape].rstrip("\n")


@pytest.mark.parametrize("shape", sorted(HOSTILE))
@pytest.mark.parametrize("field", ("finding_key", "reason"))
@pytest.mark.parametrize(
    "fmt", (format_no_fix_comment, format_validation_failed_comment), ids=("no_fix", "failed")
)
def test_fix_failure_comments_every_field(
    fmt: Callable[[str, str], str], field: str, shape: str
) -> None:
    key, reason = "F-ABCDE", "single_file: paths differ"
    body = fmt(HOSTILE[shape], reason) if field == "finding_key" else fmt(key, HOSTILE[shape])
    assert "\n" not in body
    assert_safe(body, details=0, link_ok=_no_links)
    assert _headings(body) == []


@pytest.mark.parametrize(
    "path",
    [
        "@org/team.py",
        "#12.py",
        "![x](https://tracker.example/p.png)",
        "owner/repo#34",
        "GH-5/<img>",
        "[click](https://evil.example)",
    ],
)
def test_validation_failure_with_a_hostile_model_path(path: str) -> None:
    """The round-3 finding: ``+++ b/<path>`` is model-chosen and lands in ``reason``."""
    patch = f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    checks = validate_patch(patch, expected_path="a.py", original="x = 1\n", max_lines=200)
    failed = [c for c in checks if c["result"] == "fail"]
    assert failed  # single_file at least
    reason = "; ".join(f"{c['check']}: {c['detail']}" for c in failed)
    body = format_validation_failed_comment("F-ABCDE", reason)
    assert_safe(body, details=0, link_ok=_no_links)
    assert "single_file" in body and "Nothing has been changed." in body
    assert_safe(_checks_line(checks), details=0, link_ok=_no_links)


def test_the_round_two_bug_verifier_fence_is_its_own_block() -> None:
    """``**Verifier:** ```...``: the fence must start its own line."""
    body = format_inline_comment(_gated("justification", HOSTILE["fence_leading"]))
    assert "**Verifier:** ```" not in body
    assert "\n**Verifier**\n\n```" in body
    assert body.rstrip().endswith("</details>")


# --- the helpers behind the properties ------------------------------------------------


class TestCrossReferences:
    @pytest.mark.parametrize(
        "text",
        ["see #12", "fixed in owner/repo#34", "GH-56 again", "gh-7", "(#8)", "x#9"],
    )
    def test_neutralised_outside_code(self, text: str) -> None:
        out = sanitize_comment(text)
        assert not _LIVE_REF.search(out)
        assert out.replace(ZWJ, "") == text  # reads the same

    def test_kept_inside_code(self) -> None:
        assert sanitize_comment("`#12` and\n```\nGH-5 #6\n```") == "`#12` and\n```\nGH-5 #6\n```"

    def test_not_a_reference_left_alone(self) -> None:
        # v3 (#43) is conservative: any GH-N is neutralised, BIGH-1 too
        assert sanitize_comment("issue # 12, C# code, BIGH-1, a#b") == (
            f"issue # 12, C# code, BIGH{ZWJ}-1, a#b"
        )

    def test_entities_render_literally(self) -> None:
        out = sanitize_comment("&#35;12 &#x23;3 &num;4 &#64;me &amp; AT&T")
        # "&#64;me" decodes to a mention, which v3 (#43) removes outright
        assert out == f"&amp;#{ZWJ}35;12 &amp;#x23;3 &amp;num;4  &amp; AT&T"

    def test_idempotent(self) -> None:
        once = sanitize_comment(PAYLOAD)
        assert sanitize_comment(once) == once


class TestLabelled:
    def test_one_plain_line_stays_inline(self) -> None:
        assert labelled("Verifier", "Looks right.") == ["", "**Verifier:** Looks right."]

    def test_block_gets_its_own_paragraph(self) -> None:
        block = sanitize_comment("```\nx\n```")
        assert labelled("Verifier", block) == ["", "**Verifier**", "", block]

    def test_multi_line_gets_its_own_paragraph(self) -> None:
        assert labelled("Why", "a\n- b")[1:] == ["**Why**", "", "a\n- b"]


def test_fence_drops_an_unsafe_info_string() -> None:
    assert fence("x", "python")[0] == "```python"
    assert fence("x", "```\n@victim")[0] == "```"
    assert fence("x", "py <img src=x>")[0] == "```py"


def test_truncating_through_a_code_span_neutralises_its_content() -> None:
    out = sanitize_comment("ok `@victim #12 <b>x</b> and more text`", max_chars=24)
    assert_safe(out, details=0, link_ok=_no_links)
    assert out.endswith("…") and len(out) <= 24
