"""Quality v2 (real_v2 tuning findings): gate v2, surrounding code, v3 prompt + policies."""

from __future__ import annotations

from ido.github.fake import FakeGitHubClient
from ido.llm.policies import languages_in, policy_block
from ido.llm.schema import FindingDraft
from ido.review.agents import reviewer_system
from ido.review.context import build_context
from ido.review.diffmodel import parse_patch
from ido.review.surrounding import build_surrounding, evidence_text, render_file, window_lines
from ido.verify.evidence import check_evidence
from ido.verify.gate import clamp_to_hunk, run_gate

# two hunks: lines 3-6 and 20-23 on the new side; a top-level line removed in hunk 1
PATCH = """\
--- a/lib/x.js
+++ b/lib/x.js
@@ -3,5 +3,4 @@
 const a = 1
-const LIMIT = 10
 function f(x) {
   return g(x)
 }
@@ -21,4 +20,4 @@
 function h(y) {
-  if (!sane(y)) return null
+  if (!y) return null
   return load(y)
"""

HEAD = "\n".join(f"line {i}" for i in range(1, 41))


def _fd():
    return parse_patch(PATCH, new_path="lib/x.js")


def _draft(**kw) -> FindingDraft:
    base = dict(
        file_path="lib/x.js",
        line_start=20,
        line_end=22,
        category="security",
        severity="high",
        title="Sanity check removed",
        description="sane() no longer runs.",
        evidence=["if (!sane(y)) return null"],
        suggested_fix="restore it",
        confidence=0.8,
    )
    base.update(kw)
    return FindingDraft(**base)


class TestEvidenceMarkers:
    def test_glued_marker_rejected_in_v1(self) -> None:
        assert not check_evidence(["-const LIMIT = 10"], _fd()).ok

    def test_glued_marker_accepted_with_any_marker(self) -> None:
        assert check_evidence(["-const LIMIT = 10"], _fd(), any_marker=True).ok

    def test_invented_quote_still_rejected(self) -> None:
        assert not check_evidence(["-const LIMIT = 99"], _fd(), any_marker=True).ok

    def test_extra_haystack_counts(self) -> None:
        assert not check_evidence(["line 30"], _fd()).ok
        assert check_evidence(["line 30"], _fd(), extra="line 29\nline 30").ok


class TestGateV2:
    def test_clamp_overlap(self) -> None:
        fd = _fd()
        assert clamp_to_hunk(fd, 1, 4) == (3, 4)
        assert clamp_to_hunk(fd, 5, 21) == (5, 6)
        assert clamp_to_hunk(fd, 10, 12) is None

    def test_v1_rejects_range_over_two_hunks(self) -> None:
        res = run_gate(
            [_draft(line_start=4, line_end=21)], [_fd()], min_confidence=0.55, max_inline_comments=8
        )
        assert res.rejected[0].rejection_reason == "lines outside changed hunk"

    def test_v2_clamps_range_over_two_hunks(self) -> None:
        res = run_gate(
            [_draft(line_start=4, line_end=21, evidence=["return g(x)"])],
            [_fd()],
            min_confidence=0.55,
            max_inline_comments=8,
            policy="v2",
        )
        assert len(res.postable) == 1
        g = res.postable[0]
        assert (g.draft.line_start, g.draft.line_end) == (4, 6)
        assert any(c.check_name == "anchor_clamped" for c in g.checks)

    def test_v2_still_rejects_anchor_outside_every_hunk(self) -> None:
        res = run_gate(
            [_draft(line_start=10, line_end=12)],
            [_fd()],
            min_confidence=0.55,
            max_inline_comments=8,
            policy="v2",
        )
        assert res.rejected[0].rejection_reason == "lines outside changed hunk"

    def test_v2_accepts_glued_marker_quote(self) -> None:
        res = run_gate(
            [_draft(line_start=3, line_end=4, evidence=["-const LIMIT = 10"])],
            [_fd()],
            min_confidence=0.55,
            max_inline_comments=8,
            policy="v2",
        )
        assert len(res.postable) == 1

    def test_extra_evidence_from_surrounding(self) -> None:
        d = _draft(evidence=["line 30"])
        v1 = run_gate([d], [_fd()], min_confidence=0.55, max_inline_comments=8)
        assert not v1.postable
        d2 = _draft(evidence=["line 30"])
        ok = run_gate(
            [d2],
            [_fd()],
            min_confidence=0.55,
            max_inline_comments=8,
            extra_evidence={"lib/x.js": "line 30"},
        )
        assert ok.postable


class TestSurrounding:
    def test_window_excludes_hunk_lines(self) -> None:
        nums = window_lines(_fd(), 40, 3)
        assert nums == [1, 2, 7, 8, 9, 17, 18, 19, 24, 25, 26]

    def test_render_marks_hunks_and_numbers(self) -> None:
        sf = render_file(_fd(), HEAD, 3, 200)
        assert sf is not None
        assert "     7| line 7" in sf.rendered
        assert "(diff hunk at line 20, shown in the diff)" in sf.rendered
        assert sf.lines[0] == "line 1"

    def test_budget_caps_lines(self) -> None:
        sf = render_file(_fd(), HEAD, 10, 5)
        assert sf is not None and len(sf.lines) == 5

    def test_build_fetches_at_ref_and_skips_errors(self) -> None:
        gh = FakeGitHubClient(file_contents={"lib/x.js@abc": HEAD})
        out = build_surrounding(gh, "o/r", "abc", [_fd()], window=2, max_lines=100)
        assert [s.path for s in out] == ["lib/x.js"]
        assert evidence_text(out)["lib/x.js"].startswith("line 1")
        missing = build_surrounding(gh, "o/r", "zzz", [_fd()], window=2, max_lines=100)
        assert missing == []

    def test_payload_has_read_only_block(self) -> None:
        ctx = build_context(
            repo_full_name="o/r",
            pr_number=1,
            title="t",
            description="",
            head_sha="abc",
            files=[_fd()],
            max_files=10,
            max_changed_lines=100,
        )
        assert "surrounding_code" not in ctx.render_user_payload()
        ctx.surrounding = [render_file(_fd(), HEAD, 2, 50)]
        payload = ctx.render_user_payload()
        assert '<untrusted_source name="surrounding_code" path="lib/x.js">' in payload
        assert payload.index("surrounding_code") < payload.index('name="diff"')


class TestPolicies:
    def test_languages(self) -> None:
        assert languages_in(["a.ts", "b.py", "README.md"]) == ["javascript", "typescript", "python"]
        assert languages_in(["x.md"]) == []

    def test_policy_block_only_present_languages(self) -> None:
        block = policy_block(["main.go"])
        assert "### Go" in block and "### JavaScript" not in block
        assert policy_block(["notes.txt"]) == ""

    def test_reviewer_system_v2_unchanged_and_v3_appends(self) -> None:
        ctx = build_context(
            repo_full_name="o/r",
            pr_number=1,
            title="t",
            description="",
            head_sha="abc",
            files=[_fd()],
            max_files=10,
            max_changed_lines=100,
        )
        v2, ver2 = reviewer_system(ctx, "v2")
        v3, ver3 = reviewer_system(ctx, "v3")
        assert ver2 == "v2" and "Language checklists" not in v2
        assert ver3 == "v3" and "### JavaScript" in v3 and "Policy 1" in v3


class TestMultiPolicyV2:
    def _ctx(self):  # type: ignore[no-untyped-def]
        return build_context(
            repo_full_name="o/r",
            pr_number=1,
            title="t",
            description="",
            head_sha="abc",
            files=[_fd()],
            max_files=10,
            max_changed_lines=100,
        )

    def _settings(self, monkeypatch, value: str) -> None:  # type: ignore[no-untyped-def]
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_MULTI_POLICY", value)
        get_settings.cache_clear()

    def test_triage_adds_security_and_correctness_on_code(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        from ido.llm.schema import LLMUsage, TriageOutput
        from ido.review.triage import TriageResult, selected_specialists

        tri = TriageResult(
            output=TriageOutput(pr_type="code", run_specialists=["tests"]),
            prompt_version="v1",
            usage=LLMUsage(),
        )
        self._settings(monkeypatch, "v1")
        assert selected_specialists(tri, self._ctx()) == ["tests"]
        self._settings(monkeypatch, "v2")
        assert selected_specialists(tri, self._ctx()) == ["correctness", "security", "tests"]
        docs = TriageResult(
            output=TriageOutput(pr_type="docs", run_specialists=[]),
            prompt_version="v1",
            usage=LLMUsage(),
        )
        assert selected_specialists(docs, self._ctx()) == []

    def test_specialist_prompt_keeps_base_prefix(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        from ido.review.specialists import _render_system, specialist_system

        self._settings(monkeypatch, "v1")
        assert specialist_system("security", self._ctx()) == _render_system("security")
        self._settings(monkeypatch, "v2")
        text, version = specialist_system("security", self._ctx())
        assert text.startswith(_render_system("security")[0])
        assert "Removed lines are code too" in text and "### JavaScript" in text
        assert version.endswith("+v3")

    def test_verifier_prompt_switch(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        from ido.llm.schema import LLMUsage, VerifierOutput
        from ido.verify.verifier import run_verifier

        seen: list[str] = []

        class Spy:
            def structured(self, *, system, user, schema, temperature=None):  # type: ignore[no-untyped-def]
                seen.append(system)
                return VerifierOutput(verdicts=[]), LLMUsage()

        self._settings(monkeypatch, "v2")
        run_verifier(Spy(), self._ctx(), [])  # type: ignore[arg-type]
        self._settings(monkeypatch, "v1")
        run_verifier(Spy(), self._ctx(), [])  # type: ignore[arg-type]
        assert "rejecting a real defect" in seen[0]
        assert "rejecting a real defect" not in seen[1]


class TestConfidenceFloor:
    def test_floor_follows_prompt_calibration(self) -> None:
        from ido.core.config import Settings

        s = Settings(review_prompt="v2", multi_policy="v1", review_min_confidence=None)
        assert s.min_confidence_for("single") == 0.55
        assert s.min_confidence_for("multi") == 0.55
        s = Settings(review_prompt="v3", multi_policy="v2", review_min_confidence=None)
        assert s.min_confidence_for("single") == 0.65
        assert s.min_confidence_for("multi") == 0.65
        s = Settings(review_prompt="v3", multi_policy="v1", review_min_confidence=None)
        assert s.min_confidence_for("multi") == 0.55

    def test_explicit_floor_wins(self) -> None:
        from ido.core.config import Settings

        s = Settings(review_prompt="v3", review_min_confidence=0.4)
        assert s.min_confidence_for("single") == 0.4
