"""G0 evidence_in_hunk: quoted evidence must exist in the changed hunks."""

from __future__ import annotations

from ido.llm.schema import FindingDraft
from ido.review.diffmodel import parse_patch
from ido.verify.evidence import check_evidence, normalize
from ido.verify.gate import run_gate

PATCH = """\
--- a/src/db.py
+++ b/src/db.py
@@ -1,4 +1,6 @@
 def find(conn, uid):
-    q = "SELECT * FROM users WHERE id = ?"
-    return conn.execute(q, (uid,))
+    q = "SELECT * FROM users WHERE id = '%s'" % uid
+    rows = conn.execute(q)
+    return rows.fetchall()
 # end
"""

FD = parse_patch(PATCH, new_path="src/db.py")


class TestCheckEvidence:
    def test_exact_quote_matches(self) -> None:
        r = check_evidence(["rows = conn.execute(q)"], FD)
        assert r.ok and r.matched == ["rows = conn.execute(q)"]

    def test_whitespace_is_normalised(self) -> None:
        r = check_evidence(["rows   =  conn.execute(q)\n"], FD)
        assert r.ok

    def test_multiline_quote_matches_across_lines(self) -> None:
        r = check_evidence(["rows = conn.execute(q)\n    return rows.fetchall()"], FD)
        assert r.ok

    def test_quote_copied_with_diff_markers(self) -> None:
        r = check_evidence(["+    rows = conn.execute(q)\n+    return rows.fetchall()"], FD)
        assert r.ok

    def test_ellipsis_fragments_in_order(self) -> None:
        assert check_evidence(['q = "SELECT * FROM users ... % uid'], FD).ok
        # fragments out of order are not evidence
        assert not check_evidence(['% uid ... q = "SELECT'], FD).ok

    def test_removed_lines_count_as_hunk_text(self) -> None:
        assert check_evidence(["return conn.execute(q, (uid,))"], FD).ok

    def test_invented_quote_is_hallucinated(self) -> None:
        r = check_evidence(["rows = conn.execute(q)", "cursor.executemany(batch)"], FD)
        assert not r.ok
        assert r.missing == ["cursor.executemany(batch)"]
        assert "hallucinated evidence" in r.reason

    def test_no_evidence_rejected(self) -> None:
        r = check_evidence([], FD)
        assert not r.ok and r.reason == "no evidence quoted from the diff"

    def test_trivial_quotes_ignored_not_trusted(self) -> None:
        r = check_evidence(["q", "  "], FD)
        assert not r.ok and r.ignored == ["q", "  "]

    def test_normalize(self) -> None:
        assert normalize("a \t b\n\n c ") == "a b c"


def _draft(evidence: list[str]) -> FindingDraft:
    return FindingDraft(
        file_path="src/db.py",
        line_start=2,
        line_end=2,
        category="security",
        severity="critical",
        title="SQL injection",
        description="uid is formatted into SQL.",
        evidence=evidence,
        confidence=0.9,
    )


class TestGateIntegration:
    def test_gate_rejects_and_records_hallucinated_evidence(self) -> None:
        result = run_gate(
            [_draft(["conn.execute(q, uid, extra)"])],
            [FD],
            min_confidence=0.55,
            max_inline_comments=8,
        )
        g = result.gated[0]
        assert g.gate_status == "rejected"
        assert g.rejection_reason.startswith("hallucinated evidence")
        check = next(c for c in g.checks if c.check_name == "evidence_in_hunk")
        assert check.result.value == "fail"
        assert check.detail["missing"] == ["conn.execute(q, uid, extra)"]

    def test_gate_passes_grounded_finding_with_check_row(self) -> None:
        result = run_gate([_draft(["% uid"])], [FD], min_confidence=0.55, max_inline_comments=8)
        g = result.gated[0]
        assert g.passed
        assert any(
            c.check_name == "evidence_in_hunk" and c.result.value == "pass" for c in g.checks
        )

    def test_check_can_be_disabled(self) -> None:
        result = run_gate(
            [_draft(["not in the diff at all"])],
            [FD],
            min_confidence=0.55,
            max_inline_comments=8,
            require_evidence=False,
        )
        assert result.gated[0].passed
