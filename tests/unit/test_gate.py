"""G0 gate: every deterministic rejection path + budget + ordering."""

from __future__ import annotations

from ido.llm.schema import FindingDraft
from ido.review.diffmodel import parse_patch
from ido.verify.gate import run_gate

PATCH = """\
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,4 @@
     ctx()
-    old()
+    new()
+    newer()
"""

BIG_PATCH = (
    """\
--- a/big.py
+++ b/big.py
@@ -10,1 +10,20 @@
+"""
    + "\n".join(f"+added line {i}" for i in range(1, 21))
    + "\n"
)


def _draft(**overrides) -> FindingDraft:
    base = dict(
        file_path="src/app.py",
        line_start=11,
        line_end=12,
        category="correctness",
        severity="high",
        title="Retry loop off-by-one",
        description="Loop retries once too often.",
        evidence=["new()"],  # must exist in PATCH: G0 rejects invented quotes
        suggested_fix="range(0, n)",
        confidence=0.9,
    )
    base.update(overrides)
    return FindingDraft(**base)


def _gate(drafts, **kw):
    defaults = dict(min_confidence=0.55, max_inline_comments=8)
    defaults.update(kw)
    return run_gate(drafts, [parse_patch(PATCH, new_path="src/app.py")], **defaults)


class TestG0Rejections:
    def test_file_not_in_diff(self) -> None:
        result = _gate([_draft(file_path="src/other.py")])
        assert len(result.rejected) == 1
        assert result.rejected[0].rejection_reason == "file not in diff"

    def test_lines_outside_hunk(self) -> None:
        result = _gate([_draft(line_start=100, line_end=105)])
        assert result.rejected[0].rejection_reason == "lines outside changed hunk"

    def test_low_confidence(self) -> None:
        result = _gate([_draft(confidence=0.3)])
        assert result.rejected[0].rejection_reason == "confidence below threshold"

    def test_style_low_nitpick_suppressed(self) -> None:
        result = _gate([_draft(category="style", severity="low")])
        assert "nitpick" in (result.rejected[0].rejection_reason or "")

    def test_duplicate_claim_keeps_first(self) -> None:
        result = _gate(
            [
                _draft(),
                _draft(title="Retry loop off-by-one variant", confidence=0.95),
            ]
        )
        assert len(result.postable) == 1
        assert result.gated[1].rejection_reason == f"duplicate of {result.gated[0].external_key}"

    def test_different_claims_both_kept(self) -> None:
        result = _gate(
            [
                _draft(),
                _draft(
                    title="Unhandled exception in retry loop",
                    description="The except clause swallows the error silently.",
                    line_start=12,
                    line_end=13,
                ),
            ]
        )
        assert len(result.postable) == 2


class TestG0Acceptance:
    def test_valid_draft_passes_with_checks_recorded(self) -> None:
        result = _gate([_draft()])
        g = result.postable[0]
        assert g.passed
        names = [c.check_name for c in g.checks]
        assert "file_in_diff" in names
        assert "anchor_in_hunk" in names
        assert "duplicate_claim" in names
        assert "comment_budget" in names
        assert g.hunk_header.startswith("@@")

    def test_external_keys_unique_and_shaped(self) -> None:
        result = _gate(
            [
                _draft(),
                _draft(
                    line_start=12,
                    line_end=13,
                    title="Second real issue",
                    description="Another distinct defect.",
                ),
            ]
        )
        keys = {g.external_key for g in result.gated}
        assert len(keys) == 2
        assert all(k.startswith("F-") for k in keys)


class TestBudget:
    TITLES = [
        ("SQL injection in query builder", "User input is concatenated into the SQL statement."),
        ("Race condition on shared counter", "Two goroutines increment without holding the lock."),
        ("Missing await on async call", "The coroutine result is discarded silently."),
        ("Off-by-one in bounds check", "The last element is never visited by the loop."),
        ("Hardcoded API key", "A production credential is committed in source."),
    ]

    def test_postable_capped_with_warn_check(self) -> None:
        drafts = [
            _draft(
                file_path="big.py",
                line_start=10 + i * 3,
                line_end=11 + i * 3,
                title=self.TITLES[i][0],
                description=self.TITLES[i][1],
                evidence=[f"added line {1 + i * 3}"],
            )
            for i in range(5)
        ]
        result = run_gate(
            drafts,
            [parse_patch(BIG_PATCH, new_path="big.py")],
            min_confidence=0.55,
            max_inline_comments=2,
        )
        assert len(result.postable) == 5  # all passed the gate
        budget_checks = [
            c for g in result.gated for c in g.checks if c.check_name == "comment_budget"
        ]
        warns = [c for c in budget_checks if c.result.value == "warn"]
        assert len(warns) == 3  # 5 passed, 2 posted, 3 warned

    def test_postable_ordered_by_severity_then_confidence(self) -> None:
        drafts = [
            _draft(severity="low", confidence=0.95, title="Low thing", description="d1"),
            _draft(severity="critical", confidence=0.6, title="Crit thing", description="d2"),
            _draft(severity="high", confidence=0.8, title="High thing", description="d3"),
        ]
        result = _gate(drafts)
        sev_order = [g.draft.severity for g in result.postable]
        assert sev_order == ["critical", "high", "low"]
