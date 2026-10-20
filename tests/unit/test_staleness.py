"""G1 staleness: exact-keep, fuzzy re-anchor, drop."""

from __future__ import annotations

from ido.llm.schema import FindingDraft
from ido.review.diffmodel import parse_patch
from ido.verify.staleness import reanchor

ORIG_PATCH = """\
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,4 @@
     ctx()
-    old()
+    return task(max_retries=MAX_RETRIES)
+    newer()
"""

# head moved: the same edit now lives at different lines + an extra change
FRESH_PATCH_SAME_LINES = ORIG_PATCH  # exact anchor still valid

FRESH_PATCH_MOVED = """\
--- a/src/app.py
+++ b/src/app.py
@@ -30,4 +30,5 @@
     prelude_line()
-    old()
+    return task(max_retries=MAX_RETRIES)
+    newer()
     tail()
"""

FRESH_PATCH_GONE = """\
--- a/other.py
+++ b/other.py
@@ -1,1 +1,1 @@
-a
+b
"""


def _draft(**kw) -> FindingDraft:
    base = dict(
        file_path="src/app.py",
        line_start=11,
        line_end=12,
        category="correctness",
        severity="high",
        title="Retry loop runs too many times",
        description="Loop retries once too often.",
        evidence=["return task(max_retries=MAX_RETRIES)"],
        suggested_fix="Reduce range bound.",
        confidence=0.9,
    )
    base.update(kw)
    return FindingDraft(**base)


def _gated(draft: FindingDraft):
    from ido.verify.gate import GatedFinding

    return GatedFinding(draft=draft, external_key="F-TEST1", gate_status="passed")


class TestReanchor:
    def test_unchanged_anchor_kept(self) -> None:
        outcome = reanchor(
            [_gated(_draft())],
            [parse_patch(FRESH_PATCH_SAME_LINES, new_path="src/app.py")],
            current_head_sha="newsha",
        )
        assert len(outcome.kept) == 1 and not outcome.reanchored and not outcome.dropped

    def test_moved_anchor_fuzzy_reanchored_via_evidence(self) -> None:
        outcome = reanchor(
            [_gated(_draft())],
            [parse_patch(FRESH_PATCH_MOVED, new_path="src/app.py")],
            current_head_sha="newsha",
        )
        assert len(outcome.reanchored) == 1
        g = outcome.reanchored[0]
        assert g.draft.line_start == 31  # where the changed line now lives
        assert not outcome.dropped

    def test_file_gone_dropped(self) -> None:
        outcome = reanchor(
            [_gated(_draft())],
            [parse_patch(FRESH_PATCH_GONE, new_path="other.py")],
            current_head_sha="newsha",
        )
        assert len(outcome.dropped) == 1
        assert outcome.dropped[0][1] == "file no longer in diff"

    def test_no_match_dropped(self) -> None:
        outcome = reanchor(
            [
                _gated(
                    _draft(
                        evidence=["totally absent content everywhere"],
                        title="Completely Different Words Here",
                    )
                )
            ],
            [parse_patch(FRESH_PATCH_MOVED, new_path="src/app.py")],
            current_head_sha="newsha",
        )
        assert len(outcome.dropped) == 1
        assert outcome.dropped[0][1] == "anchor stale, no fuzzy match"

    def test_stale_property(self) -> None:
        outcome = reanchor(
            [_gated(_draft())],
            [parse_patch(FRESH_PATCH_MOVED, new_path="src/app.py")],
            current_head_sha="newsha",
        )
        assert outcome.stale
