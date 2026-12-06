"""Regressions from the independent review of PR #40 (comment renderer + check run).

Each test reproduces one way model-written text could escape the sanitizer or
the poster, or a way the check run could fail a posted review.
"""

from __future__ import annotations

import re
import uuid

import pytest

from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import (
    code_span,
    escape_table_pipes,
    fence,
    first_code_block,
    one_line,
    open_fence,
    sanitize_comment,
)
from ido.llm.schema import FindingDraft
from ido.review.check_run import publish_check_run
from ido.review.poster import Receipt, format_inline_comment, format_summary
from ido.verify.gate import CheckRecord, CheckResult, GatedFinding

LIVE_MENTION = re.compile(r"@[A-Za-z0-9]")
ATTACK = "<img src=https://evil.example/p.png> @victim [win](https://evil.example/x)"


def _outside_code(md: str) -> str:
    """The text of ``md`` outside fenced blocks (CommonMark fence rules) and code spans."""
    out: list[str] = []
    marker: str | None = None
    for line in md.splitlines():
        m = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                marker = m.group(1)
                continue
            out.append(re.sub(r"(?<!\\)(`+)(?!`).*?(?<!`)\1(?!`)", "", line))
        elif (m and m.group(1)[0] == marker[0] and len(m.group(1)) >= len(marker)) and not m.group(
            2
        ).strip():
            marker = None
    return "\n".join(out)


def _assert_attack_neutralised(out: str) -> None:
    live = _outside_code(out)
    assert "<img" not in live
    assert not LIVE_MENTION.search(live)
    assert "https://evil" not in live and "](" not in live
    assert open_fence(out) is None


# --- 1. fences ------------------------------------------------------------------


class TestFences:
    @pytest.mark.parametrize(
        "text",
        [
            # closed by an indented fence (CommonMark allows 0-3 spaces)
            f"```\nx = 1\n   ```\n{ATTACK}\n```",
            f"```\nx = 1\n ```\n{ATTACK}\n```",
            # a tilde fence the old parser did not see
            f"~~~\n```\n~~~\n{ATTACK}\n```",
            # backticks in the info string: not a fence in CommonMark
            f"``` x`y\n{ATTACK}\n```",
            # a longer closer than the opener still closes
            f"```\nx\n``````\n{ATTACK}\n```",
        ],
    )
    def test_model_fence_cannot_be_closed_early(self, text: str) -> None:
        _assert_attack_neutralised(sanitize_comment(text))

    def test_attack_through_the_poster(self) -> None:
        g = _g(description=f"See:\n```\nx\n   ```\n{ATTACK}\n```")
        body = format_inline_comment(g)
        _assert_attack_neutralised(body)

    def test_code_is_refenced_with_our_own_fence(self) -> None:
        out = sanitize_comment("intro\n  ~~~python\n  a = '```'\n  ~~~\nafter")
        assert out.splitlines() == ["intro", "````python", "a = '```'", "````", "after"]

    def test_indented_four_is_content_not_closer(self) -> None:
        out = sanitize_comment("```\n    ```\n<b>still code</b>\n```")
        assert "<b>still code</b>" in out  # CommonMark: still inside the block
        assert open_fence(out) is None

    def test_unterminated_fence_runs_to_end_and_is_closed(self) -> None:
        out = sanitize_comment("text\n```js\n<img src=x> @a")
        assert out.splitlines() == ["text", "```js", "<img src=x> @a", "```"]

    def test_info_string_is_reduced_to_a_word(self) -> None:
        out = sanitize_comment("```python title=<b>x</b>\npass\n```")
        assert out.splitlines()[0] == "```python"

    def test_text_line_never_becomes_a_fence(self) -> None:
        out = sanitize_comment("<b>~~~</b>\n<img src=x>@victim\n<i>```</i>")
        assert open_fence(out) is None
        assert not LIVE_MENTION.search(out)

    def test_truncation_closes_the_fence(self) -> None:
        out = sanitize_comment("```\n" + "x\n" * 500 + "```\n" + ATTACK, max_chars=100)
        assert len(out) <= 100
        assert open_fence(out) is None

    def test_truncation_does_not_leave_an_open_code_span(self) -> None:
        out = sanitize_comment("aaa `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`", max_chars=12)
        assert len(out) <= 12
        assert "\\`" in out  # the lone backtick is literal now

    def test_first_code_block_uses_commonmark_rules(self) -> None:
        prose, code, info = first_code_block("fix:\n```suggestion\na\n   ```\nafter")
        assert (prose, code, info) == ("fix:\nafter", "a", "suggestion")


# --- 2. mentions -------------------------------------------------------------------


class TestMentions:
    @pytest.mark.parametrize(
        "text",
        [
            "`x`@team",
            "`x`@org/team please",
            "see @alice",
            "x@bob",
            "&#64;carol and &#x40;dave and &commat;erin",
            "\\@frank",
            "**@grace**",
            "- a `x\n- @heidi `",  # a code span cannot open on one line, close on the next
            "[@ivan](https://x)",
        ],
    )
    def test_no_live_mention(self, text: str) -> None:
        out = sanitize_comment(text)
        assert not LIVE_MENTION.search(_outside_code(out)), out
        assert not re.search(r"&(#0*64|#x0*40|commat);", out, re.I)

    def test_mention_in_real_code_span_is_kept_verbatim(self) -> None:
        assert sanitize_comment("use `@decorator` here") == "use `@decorator` here"

    def test_mention_in_code_block_is_kept_verbatim(self) -> None:
        assert "@Override" in sanitize_comment("```java\n@Override\n```")

    def test_one_line_neutralises_mentions(self) -> None:
        assert not LIVE_MENTION.search(one_line("`x`@team title", 100))


class TestLinksAndHtml:
    def test_reference_links_cannot_form(self) -> None:
        out = sanitize_comment("[click][r]\n\n[r]: //evil.example")
        assert "\\[click]" in out and "\\[r]:" in out

    def test_angle_brackets_are_escaped(self) -> None:
        out = sanitize_comment("a <!-- hidden\npayload --> b <x")
        assert "hidden" not in out and "payload" not in out
        assert "&lt;x" in out  # v3 (#43): every "<" outside code becomes "&lt;"

    def test_bare_www_link_removed(self) -> None:
        assert "evil" not in sanitize_comment("go to www.evil.example now")


# --- 3. suggestion blocks ------------------------------------------------------------


def _g(**kw) -> GatedFinding:
    base = dict(
        file_path="app/a.py",
        line_start=10,
        line_end=10,
        category="correctness",
        severity="high",
        title="Off by one",
        description="The loop skips the last item.",
        evidence=["for i in range(n - 1):"],
        suggested_fix="```suggestion\nfor i in range(n):\n```",
        confidence=0.9,
    )
    base.update(kw)
    return GatedFinding(draft=FindingDraft(**base), external_key="F-H1", gate_status="passed")


class TestSuggestion:
    def test_single_line_fix_on_single_line_anchor(self) -> None:
        assert "```suggestion\nfor i in range(n):\n```" in format_inline_comment(_g())

    def test_no_suggestion_when_anchor_was_clamped(self) -> None:
        g = _g()
        g.checks.append(
            CheckRecord("anchor_clamped", CheckResult.warn, {"from": [8, 10], "to": [10, 10]})
        )
        body = format_inline_comment(g)
        assert "```suggestion" not in body and "```python\nfor i in range(n):\n```" in body

    def test_no_suggestion_when_line_count_differs(self) -> None:
        g = _g(suggested_fix="```suggestion\nfor i in range(n):\n    pass\n```")
        assert "```suggestion" not in format_inline_comment(g)

    def test_no_suggestion_for_a_multi_line_finding(self) -> None:
        g = _g(line_start=10, line_end=11)
        assert "```suggestion" not in format_inline_comment(g)


# --- 4. check run never fails the job --------------------------------------------------


class _Session:
    def __init__(self, fail: bool = False) -> None:
        self.added: list = []
        self.fail = fail

    def add(self, obj) -> None:
        if self.fail:
            raise RuntimeError("db down")
        self.added.append(obj)


class _Job:
    id = uuid.UUID("00000000-0000-0000-0000-000000000042")


def _publish(gh, session=None, **kw):
    session = session or _Session()
    args = dict(
        job=_Job(),
        repo_full_name="o/r",
        head_sha="abc",
        postable=[_g(severity="critical")],
        receipt=Receipt(1, 0.01, "m", 5),
        enabled=True,
        fail_on="critical",
    )
    args.update(kw)
    return publish_check_run(session, gh, **args), session  # type: ignore[arg-type]


class TestCheckRunNeverRaises:
    def test_unexpected_client_exception(self) -> None:
        resp, session = _publish(FakeGitHubClient(check_run_error=RuntimeError("boom")))
        assert resp is None
        assert [e.action for e in session.added] == ["check_run_failed"]
        assert session.added[0].payload["error"] == "RuntimeError"

    def test_bad_policy_value(self) -> None:
        resp, session = _publish(FakeGitHubClient(), fail_on="urgent")
        assert resp is None and session.added[0].payload["error"] == "ValueError"

    def test_receipt_callable_that_raises(self) -> None:
        def broken() -> Receipt:
            raise KeyError("cost_usd")

        resp, _ = _publish(FakeGitHubClient(), receipt=broken)
        assert resp is None

    def test_audit_failure_is_swallowed(self) -> None:
        resp, _ = _publish(FakeGitHubClient(check_run_error=RuntimeError("x")), _Session(fail=True))
        assert resp is None


# --- 5. table cells ------------------------------------------------------------------------


def _cells(row: str) -> list[str]:
    """Split a GFM table row the way GitHub does: a backslash escapes the next char."""
    cells, buf, i = [], "", 0
    while i < len(row):
        if row[i] == "\\" and i + 1 < len(row):
            buf += row[i : i + 2]
            i += 2
            continue
        if row[i] == "|":
            cells.append(buf)
            buf = ""
        else:
            buf += row[i]
        i += 1
    cells.append(buf)
    return cells[1:-1]  # leading and trailing pipes


class TestTableCells:
    @staticmethod
    def _row(title: str, path: str = "src/a.py") -> str:
        summary = format_summary(
            postable=[_g(title=title, file_path=path)],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v1",
            model_id="m",
        )
        return next(ln for ln in summary.splitlines() if ln.startswith("| 🟠 |"))

    @pytest.mark.parametrize(
        "title",
        ["a | b", "a \\| b", "a \\\\| b", "line one\nline | two", "trailing \\", "\\\\\\|x"],
    )
    def test_title_stays_in_its_cell(self, title: str) -> None:
        row = self._row(title)
        assert len(_cells(row)) == 4, row  # dot, title, where, confidence

    @pytest.mark.parametrize("path", ["src/we|ird.py", "src/a\\|b.py"])
    def test_path_stays_in_its_cell(self, path: str) -> None:
        row = self._row("a title", path)
        assert len(_cells(row)) == 4, row  # dot, title, where, confidence

    def test_escape_table_pipes(self) -> None:
        assert escape_table_pipes("a|b") == "a\\|b"
        assert escape_table_pipes("a\\|b") == "a\\|b"
        assert escape_table_pipes("a\\\\|b") == "a\\\\\\|b"


# --- shared helpers ----------------------------------------------------------------------


def test_public_helpers() -> None:
    assert code_span("a`b") == "``a`b``"
    assert code_span("`x`") == "`` `x` ``"
    assert one_line("multi\nline\ttitle", 50) == "multi line title"
    assert fence("x = '```'", "py") == ["````py", "x = '```'", "````"]


def test_teaching_evidence_fence_stays_inside_the_quote() -> None:
    from ido.teaching.config import TeachingConfig

    g = _g(evidence=["```py", "~~~"], description="The loop skips the last item, see below.")
    body = format_inline_comment(g, TeachingConfig())
    assert open_fence(body) is None
    assert body.rstrip().endswith("verified by G0*")  # nothing swallowed the footer
