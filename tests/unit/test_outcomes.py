"""Acceptance tracking rules (ido.outcomes): the pure parts."""

from __future__ import annotations

import pytest

from ido.outcomes import block_present, effective_outcome, flagged_block

FILE = """MAX_RETRIES = 3
# helper below
def run(task):
    for i in range(0, MAX_RETRIES + 1):
        try:
            return task()
        except Exception:
            continue
"""


class TestEffectiveOutcome:
    @pytest.mark.parametrize(
        ("human", "observed", "expected"),
        [
            (None, None, "open"),
            ("OPEN", None, "open"),
            (None, "open", "open"),
            (None, "fixed", "fixed"),
            (None, "ignored", "ignored"),
            ("OPEN", "fixed", "fixed"),  # reopened by a human: back to what Ido saw
            ("RESOLVED", None, "accepted"),
            ("RESOLVED", "fixed", "accepted"),
            ("DISMISSED", "fixed", "dismissed"),  # "fixed" never beats a dismissal
            ("FALSE_POSITIVE", "fixed", "rejected"),
            ("DISMISSED", "ignored", "dismissed"),
            ("RESOLVED", "ignored", "accepted"),
            (None, "something-else", "open"),
        ],
    )
    def test_human_decision_wins_then_observation(self, human, observed, expected) -> None:
        assert effective_outcome(human, observed) == expected


class TestFlaggedBlock:
    def test_takes_the_flagged_lines_normalised(self) -> None:
        assert flagged_block(FILE, 3, 4) == "def run(task):\nfor i in range(0, MAX_RETRIES + 1):"

    def test_out_of_range_or_inverted_is_untracked(self) -> None:
        assert flagged_block(FILE, 50, 60) == ""
        assert flagged_block(FILE, 4, 3) == ""
        assert flagged_block(FILE, 0, 2) == ""

    def test_trivial_lines_are_untracked(self) -> None:
        assert flagged_block("x = 1\n}\n\n", 2, 3) == ""
        assert flagged_block("return\n", 1, 1) == ""

    def test_long_range_is_capped(self) -> None:
        text = "\n".join(f"value_{i} = compute({i})" for i in range(100))
        block = flagged_block(text, 1, 100)
        assert block.count("\n") == 39  # 40 lines


class TestBlockPresent:
    def test_same_lines_anywhere_count_as_present(self) -> None:
        block = flagged_block(FILE, 3, 4)
        moved = "import time\n\n" + FILE.replace("    for", "        for")  # moved, re-indented
        assert block_present(block, moved)

    def test_changed_line_is_absent(self) -> None:
        block = flagged_block(FILE, 3, 4)
        fixed = FILE.replace("MAX_RETRIES + 1)", "MAX_RETRIES)")
        assert not block_present(block, fixed)

    def test_partial_line_match_is_not_presence(self) -> None:
        block = flagged_block(FILE, 4, 4)
        longer = FILE.replace(
            "for i in range(0, MAX_RETRIES + 1):", "for i in range(0, MAX_RETRIES + 1): # x"
        )
        assert not block_present(block, longer)

    def test_lines_must_stay_contiguous(self) -> None:
        block = flagged_block(FILE, 3, 4)
        split = FILE.replace("def run(task):\n", "def run(task):\n    log('start')\n")
        assert not block_present(block, split)
