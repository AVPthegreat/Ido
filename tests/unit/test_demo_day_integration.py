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


# --- #38 deferred proofs on #40's layout, through #43's guard ----------------------


_PROVEN = {
    "status": "proven",
    "language": "javascript",
    "head_sha": "c0ffee0123",
    "expected_exception": "AssertionError",
    "tests": [{"test": "t", "outcome": "failed", "exc_type": "AssertionError", "message": "x"}],
}


class TestDeferredProofEdits:
    def test_comment_key_reads_every_layout(self) -> None:
        from ido.review.poster import comment_key, format_inline_comment
        from ido.teaching.config import TeachingConfig

        g = _finding()
        assert comment_key(format_inline_comment(g)) == "F-1"
        assert comment_key(format_inline_comment(g, TeachingConfig())) == "F-1"
        assert comment_key("**X** — t\n\n*F-9 · confidence 0.90 · verified by G0*") == "F-9"
        assert comment_key("no footer here") is None

    def test_proof_edit_is_guarded_and_keeps_the_marker(self) -> None:
        from ido.review.poster import PROOF_MARKER, format_inline_comment, with_proof_result

        before = render_guard.fallback_counts()
        body = format_inline_comment(_finding())
        new = with_proof_result(body, _PROVEN)
        assert PROOF_MARKER in new and "· ✅ PROVEN · " in new.split("\n", 1)[0]
        assert check(new) == [] and render_guard.guard(new) == new
        assert render_guard.fallback_counts() == before
        # idempotent: a second edit replaces the section
        assert with_proof_result(new, _PROVEN) == new

    def test_hostile_reason_in_a_not_proven_edit_renders_nothing(self) -> None:
        from ido.review.poster import format_inline_comment, with_proof_result

        proof = {
            "status": "not_proven",
            "head_sha": "abc1234",
            "reason": "<img src=x> @victim #12 https://evil.example `` ``` ",
        }
        new = with_proof_result(format_inline_comment(_finding()), proof)
        assert check(new) == []

    def test_summary_final_line_keeps_blob_links(self) -> None:
        from ido.review.poster import proofs_final_line, with_proofs_final

        summary = format_summary(
            postable=[_finding()],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v",
            model_id="m",
            repo_full_name="o/r",
            head_sha="abc1234",
            proofs_pending=1,
        )
        stored = str(summary)  # what the database gives back: a plain str
        new = with_proofs_final(stored, proofs_final_line(proven=1, total=1))
        assert "Proof tests finished: 1 of 1 proven." in new
        url = blob_url("o/r", "abc1234", "a.py", 1, 1)
        assert isinstance(new, Guarded) and url in new.trusted_links
        assert render_guard.guard(new) == new  # the client's re-check keeps the table


# --- #39 prodfix bodies under the render guard -----------------------------------------


class TestProdfixBodies:
    def test_merged_comment_keeps_its_revert_link(self) -> None:
        from types import SimpleNamespace

        from ido.prodfix.worker import _merged_comment

        incident = SimpleNamespace(
            external_key="PF-1",
            confidence=0.97,
            evidence={"proof": {"isolation": "jail", "existing_tests": "passed"}},
            merge_sha="a" * 40,
            fix_commit_sha="b" * 40,
            revert_branch="ido/fix/revert-pf-1",
        )
        repo = SimpleNamespace(full_name="acme/shop", default_branch="main")
        before = render_guard.fallback_counts()
        body = _merged_comment(incident, repo, [], "")  # type: ignore[arg-type]
        url = "https://github.com/acme/shop/compare/main...ido/fix/revert-pf-1?expand=1"
        assert isinstance(body, Guarded) and url in body.trusted_links
        assert render_guard.guard(body) == body  # post_issue_comment's re-check
        assert render_guard.fallback_counts() == before

    def test_suspect_pr_is_named_without_a_live_reference(self) -> None:
        import inspect

        from ido.prodfix import worker

        src = inspect.getsource(worker._pr_body)
        assert "PR #{" not in src and "PR {suspect.pr_number}" in src


# --- the sanitizer's verify step allows no HTML at all ------------------------------


def test_sanitizer_verifies_with_no_layout_tags() -> None:
    """3000-seed fence fuzz, seeds 1104 1597 1684 1988 2250 2579: a code span the
    sanitizer kept paired differently once laid out, and a model-written
    <details> went live. The verify step used the guard's check, which allows
    the layout's own <details>; model text now gets no allowed tags."""
    import random

    from tests.unit.test_fence_fuzz import _check_review, _finding, _proof

    assert check("<details>", allowed_tags=()) != [] and check("<details>") == []
    for seed in (1104, 1597, 1684, 1988, 2250, 2579):
        r = random.Random(seed)
        g = _finding(r)
        _check_review(g, _proof(r))
