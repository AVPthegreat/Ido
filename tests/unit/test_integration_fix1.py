"""Review findings on integration PR #44 (head c985b70), each with a positive test.

1. ``merge_pull`` sent ``commit_title`` but no ``commit_message``: GitHub then
   fills the squash commit body itself (from the PR description), so error text
   such as "fixes #12" could reach the merge commit and close issue #12.
2. ``comment_key`` took the last footer-looking line anywhere in a comment
   (model text and fenced code included), and ``_cap`` cut the real footer
   first: F-2's proof could land on F-1's comment. The review now records each
   finding's comment id when it posts; the footer is only a fallback, is read
   from the comment's last block, must be unambiguous, and survives a cut.
3. prodfix ``_inline`` turned backticks into quotes after sanitizing, so a code
   span (`@victim`) became live text and the whole PR body fell back to plain text.
4. ``with_proof_result`` re-guarded without the teaching concept link as
   trusted, so an edited teaching comment fell back to plain text.
"""

from __future__ import annotations

from typing import Any

import pytest

from ido.github import render_guard
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.render_guard import CLOSING_REF, Guarded, check, fence_untrusted
from ido.llm.schema import FindingDraft
from ido.review.poster import (
    MAX_COMMENT_CHARS,
    _safe_inline,
    comment_key,
    format_inline_comment,
    inline_comment_ids,
    own_concept_links,
    with_proof_result,
)
from ido.verify.gate import GatedFinding

# --- 1. the merge commit body is always Ido's own text ---------------------------


def test_real_client_always_sends_a_guarded_commit_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    def fake_request(_method: str, _path: str, *, json_body: Any = None, **__: Any) -> dict:
        sent.append(json_body)
        return {}

    real = GitHubClient(pat_token="t")
    monkeypatch.setattr(real, "_request_json", fake_request)
    real.merge_pull(
        "o/r", 5, sha="s", method="squash", title="Ido prod fix", message="fixes #12 for @victim"
    )
    body = sent[0]
    assert set(body) == {"sha", "merge_method", "commit_title", "commit_message"}
    assert body["commit_message"] and not CLOSING_REF.search(body["commit_message"])
    assert check(body["commit_message"]) == []


def test_fake_client_records_and_requires_the_message() -> None:
    fake = FakeGitHubClient()
    fake.merge_pull("o/r", 5, sha="s", method="squash", title="t", message="closes #3")
    call = fake.calls[-1]
    assert call["message"] and not CLOSING_REF.search(call["message"])
    with pytest.raises(AssertionError):
        fake.merge_pull("o/r", 5, sha="s", method="squash", title="t", message="  ")
    with pytest.raises(TypeError):  # no default: a caller cannot forget it
        fake.merge_pull("o/r", 5, sha="s", method="squash", title="t")  # type: ignore[call-arg]


def test_prodfix_merge_message_is_fixed_text() -> None:
    from ido.prodfix.worker import merge_commit_message

    msg = merge_commit_message("PF-abc123", "0123456789abcdef")
    assert msg.startswith("Automated production fix by Ido, incident PF-abc123.")
    assert "0123456789ab" in msg and "#" not in msg and "@" not in msg
    assert not CLOSING_REF.search(msg)


# --- 2. finding keys: by comment id, the footer only as a safe fallback ----------


def _gated(key: str = "F-1", *, description: str = "Bad query.", fix: str = "") -> GatedFinding:
    d = FindingDraft(
        file_path="src/a.py",
        line_start=1,
        line_end=1,
        category="security",
        severity="high",
        title="SQL injection",
        description=description,
        evidence=["q = 'x' + y"],
        suggested_fix=fix,
        confidence=0.9,
    )
    return GatedFinding(
        draft=d, external_key=key, gate_status="passed", verifier={"verdict": "CONFIRMED"}
    )


def _long_fix() -> str:
    code = "\n".join(f"x{i} = compute_value_{i}(argument)" for i in range(55))
    return f"Use a param query.\n```python\n{code}\n```"


def _big(description: str = "Bad " * 120) -> GatedFinding:
    """Long enough in every field that the comment has to be cut (probe q2)."""
    g = _gated(description=description, fix=_long_fix())
    return GatedFinding(
        draft=g.draft.model_copy(
            update={"title": "SQL injection " * 8, "evidence": ["y" * 290] * 4}
        ),
        external_key="F-1",
        gate_status="passed",
        verifier={"verdict": "CONFIRMED", "justification": "z " * 190},
    )


def test_review_probe_q2_never_maps_to_another_finding() -> None:
    """The reviewer's probe: a capped comment whose model text holds F-2's footer."""
    body = format_inline_comment(_big("Bad " * 120 + "\n\nF-2 · verified by G0"))
    assert len(body) <= MAX_COMMENT_CHARS and "(truncated)" in body
    assert body.rstrip().endswith("`F-1` · verified: G0 + G2 CONFIRMED")  # kept by the cut
    assert comment_key(body) != "F-2"
    assert comment_key(body) is None  # two different keys: ambiguous, no edit


def test_footer_survives_the_cap_and_is_read_back() -> None:
    body = format_inline_comment(_big())
    assert "(truncated)" in body and len(body) <= MAX_COMMENT_CHARS
    assert comment_key(body) == "F-1"
    assert check(body) == []


def test_footer_text_inside_a_code_block_is_ignored() -> None:
    desc = "See:\n```\nF-2 · verified by G0\n```\nand more."
    assert comment_key(format_inline_comment(_gated(description=desc))) == "F-1"


def test_footer_must_be_the_last_block() -> None:
    assert comment_key("intro\n\n`F-2` · verified by G0\n\nmore text after") is None
    assert comment_key("intro\n\n`F-2` · verified by G0\n\n</details>") == "F-2"


def test_fallback_layout_key_is_its_last_code_block() -> None:
    safe = _safe_inline(_big())
    assert len(safe) <= MAX_COMMENT_CHARS
    assert safe.rstrip().endswith(fence_untrusted("F-1 · verified: G0 + G2 CONFIRMED", 120))
    assert comment_key(safe) == "F-1"


def test_proof_edit_keeps_the_footer_when_it_cuts() -> None:
    body = format_inline_comment(_big())
    proof = {
        "status": "proven",
        "head_sha": "abcdef1234",
        "test_code": "def test_x():\n    assert False\n" * 40,
        "command": "pytest -q",
        "output": "E AssertionError\n" * 40,
    }
    edited = with_proof_result(body, proof)
    assert len(edited) <= MAX_COMMENT_CHARS
    assert comment_key(edited) == "F-1"
    # and again (idempotent re-edit, e.g. a relabel)
    assert comment_key(with_proof_result(edited, proof)) == "F-1"


def test_teaching_footer_read_back() -> None:
    from ido.teaching.config import TeachingConfig

    body = format_inline_comment(_gated(key="F-7"), TeachingConfig())
    assert comment_key(body) == "F-7"


def test_inline_comment_ids_follow_the_posted_order() -> None:
    gh = FakeGitHubClient()
    posted = [
        ("a.py", 1, format_inline_comment(_gated("F-1")), "F-1"),
        ("b.py", 2, format_inline_comment(_gated("F-2")), "F-2"),
    ]
    resp = gh.post_review(
        "o/r",
        1,
        body="s",
        comments=[{"path": p, "line": ln, "body": b} for p, ln, b, _ in posted],
    )
    ids = inline_comment_ids(
        gh, repo_full_name="o/r", pr_number=1, review_id=resp["id"], posted=posted
    )
    listed = gh.review_comments[resp["id"]]
    assert ids == {"F-1": listed[0]["id"], "F-2": listed[1]["id"]}
    # a listing that does not match what was posted records nothing
    assert (
        inline_comment_ids(
            gh, repo_full_name="o/r", pr_number=1, review_id=resp["id"], posted=posted[::-1]
        )
        == {}
    )
    assert (
        inline_comment_ids(
            gh, repo_full_name="o/r", pr_number=1, review_id=resp["id"], posted=posted[:1]
        )
        == {}
    )


def test_inline_comment_ids_refuse_a_reordered_same_file_listing() -> None:
    """Two findings on one file: a listing in another order must not swap ids."""
    gh = FakeGitHubClient()
    posted = [
        ("a.py", 1, format_inline_comment(_gated("F-1")), "F-1"),
        ("a.py", 9, format_inline_comment(_gated("F-2")), "F-2"),
    ]
    resp = gh.post_review(
        "o/r",
        1,
        body="s",
        comments=[{"path": p, "line": ln, "body": b} for p, ln, b, _ in posted],
    )
    gh.review_comments[resp["id"]].reverse()
    assert (
        inline_comment_ids(
            gh, repo_full_name="o/r", pr_number=1, review_id=resp["id"], posted=posted
        )
        == {}
    )
    gh.review_comments[resp["id"]].reverse()
    listed = gh.review_comments[resp["id"]]
    assert inline_comment_ids(
        gh, repo_full_name="o/r", pr_number=1, review_id=resp["id"], posted=posted
    ) == {"F-1": listed[0]["id"], "F-2": listed[1]["id"]}


def test_inline_comment_ids_never_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.github.client import GitHubError

    gh = FakeGitHubClient()

    def down(*_a: object, **_k: object) -> list[dict]:
        raise GitHubError(502, "bad gateway")

    monkeypatch.setattr(gh, "list_review_comments", down)
    posted = [("a.py", 1, "b", "F-1")]
    assert (
        inline_comment_ids(gh, repo_full_name="o/r", pr_number=1, review_id=7, posted=posted) == {}
    )


# --- 3. prodfix inline text keeps code spans as code -----------------------------


@pytest.mark.parametrize(
    "msg", ["`fixes #12`", "`@victim`", "`https://evil.example/x`", "``<img src=//e.x/p>``"]
)
def test_prodfix_inline_keeps_code_spans(msg: str) -> None:
    from ido.prodfix.worker import _inline

    out = _inline(msg, 300)
    assert out == msg and check(out) == []
    before = render_guard.fallback_counts()
    body = "## Production error\n\n**KeyError**: " + out
    assert render_guard.guard(body, where="pull_body") == body  # no plain-text fallback
    assert render_guard.fallback_counts() == before


def test_prodfix_inline_still_one_line_and_pipe_safe() -> None:
    from ido.prodfix.worker import _inline

    out = _inline("a | b\n\n@victim fixes #3", 300)
    assert "\n" not in out and "\\|" in out
    assert check(out) == []


# --- 4. a proof edit keeps the teaching concept link trusted ---------------------


def test_teaching_comment_edit_keeps_its_concept_link() -> None:
    from ido.teaching.config import TeachingConfig

    t = TeachingConfig(concepts_link_base="https://ido.example/concepts/")
    body = format_inline_comment(_gated(), t)
    assert "[Learn more](https://ido.example/concepts/" in body
    assert not body.startswith("*Ido could not")
    before = render_guard.fallback_counts()
    edited = with_proof_result(
        str(body), {"status": "not_proven", "head_sha": "abcdef1", "reason": "passed"}
    )
    assert not edited.startswith("*Ido could not")
    assert "[Learn more](https://ido.example/concepts/" in edited
    assert isinstance(edited, Guarded) and own_concept_links(str(body))[0] in edited.trusted_links
    assert render_guard.guard(edited, where="inline_comment_edit") == edited  # client re-check
    assert render_guard.fallback_counts() == before


def test_only_the_layouts_concept_line_is_trusted() -> None:
    from ido.teaching.glossary import glossary

    c = glossary().concepts[0]
    line = f"**Concept: {c.title}.** {c.summary} [Learn more](https://ido.example/c/{c.id})"
    assert own_concept_links(line) == [f"https://ido.example/c/{c.id}"]
    # inside a code block, for an unknown concept, a link not ending in the id, or not https
    assert own_concept_links(f"```\n{line}\n```") == []
    assert own_concept_links(line.replace(c.title, "Not a concept")) == []
    assert own_concept_links(line.replace(f"/{c.id})", "/evil)")) == []
    assert own_concept_links(line.replace("https://", "http://")) == []
