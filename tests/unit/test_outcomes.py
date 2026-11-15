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
    def test_takes_the_flagged_lines_as_a_code_stream(self) -> None:
        assert flagged_block(FILE, 3, 4) == "defrun(task):foriinrange(0MAX_RETRIES+1):"

    def test_out_of_range_or_inverted_is_untracked(self) -> None:
        assert flagged_block(FILE, 50, 60) == ""
        assert flagged_block(FILE, 4, 3) == ""
        assert flagged_block(FILE, 0, 2) == ""

    def test_trivial_lines_are_untracked(self) -> None:
        assert flagged_block("x = 1\n}\n\n", 2, 3) == ""
        assert flagged_block("return\n", 1, 1) == ""
        assert flagged_block("# a long comment that is not code at all\n", 1, 1, "a.py") == ""

    def test_long_range_is_capped(self) -> None:
        text = "\n".join(f"value_{i} = compute({i})" for i in range(100))
        block = flagged_block(text, 1, 100)
        assert block.endswith("value_39=compute(39)")


class TestBlockPresent:
    block = flagged_block(FILE, 3, 4)

    def test_moved_and_reindented_code_is_present(self) -> None:
        moved = "import time\n\n" + FILE.replace("    for", "        for")
        assert block_present(self.block, moved)

    def test_changed_code_is_absent(self) -> None:
        assert not block_present(self.block, FILE.replace("MAX_RETRIES + 1)", "MAX_RETRIES)"))

    def test_partial_match_counts_as_present(self) -> None:
        # conservative: extra code after the flagged code is not proof of a fix
        longer = FILE.replace("MAX_RETRIES + 1):", "MAX_RETRIES + 1):  # retry")
        assert block_present(self.block, longer)

    def test_inserted_code_inside_the_block_is_a_change(self) -> None:
        split = FILE.replace("def run(task):\n", "def run(task):\n    log('start')\n")
        assert not block_present(self.block, split)

    @pytest.mark.parametrize(
        "formatted",
        [
            # a formatter re-wraps the call over several lines, with a trailing comma
            FILE.replace(
                "for i in range(0, MAX_RETRIES + 1):",
                "for i in range(\n        0,\n        MAX_RETRIES + 1,\n    ):",
            ),
            # a comment line inserted inside the flagged lines
            FILE.replace("def run(task):\n", "def run(task):\n    # TODO: tidy this up\n"),
            # a trailing comment, tabs, CRLF line ends
            FILE.replace("def run(task):", "def run(task):  # entry point").replace("\n", "\r\n"),
            # the whole file reformatted: every line re-indented, blank lines added
            "\n\n".join("\t" + line for line in FILE.splitlines()),
        ],
    )
    def test_pure_formatting_is_never_a_change(self, formatted: str) -> None:
        block = flagged_block(FILE, 3, 4, "src/retry.py")
        assert block_present(block, formatted, "src/retry.py")

    def test_quote_style_is_not_a_change(self) -> None:
        text = 'query = "SELECT * FROM t WHERE id = " + user_id;\n'
        block = flagged_block(text, 1, 1)
        assert block_present(block, "query = 'SELECT * FROM t WHERE id = ' + user_id\n")


class TestCommentsByLanguage:
    def test_c_lines_starting_with_star_or_dashes_are_code(self) -> None:
        c = "int f(int *p, int i) {\n    *p = 0;\n    --i;\n    return i;\n}\n"
        block = flagged_block(c, 2, 4, "src/f.c")
        assert block == "*p=0--ireturni"
        assert not block_present(block, c.replace("*p = 0;", "*p = 1;"), "src/f.c")
        assert not block_present(block, c.replace("--i;", "i--;"), "src/f.c")

    def test_python_floor_division_is_code(self) -> None:
        py = "def half(total):\n    return total // 2 + offset\n"
        block = flagged_block(py, 2, 2, "pkg/half.py")
        assert block == "returntotal//2+offset"
        assert not block_present(block, py.replace("// 2", "// 3"), "pkg/half.py")

    def test_c_block_and_line_comments_are_ignored(self) -> None:
        c = "void g(void) {\n    buf[n] = read_input();\n    free(buf);\n}\n"
        commented = (
            "void g(void) {\n    /* bounds are checked by the caller\n"
            "     * (see read_input)\n     */\n"
            "    buf[n] = read_input(); // unchecked\n    free(buf);\n}\n"
        )
        block = flagged_block(c, 2, 3, "g.c")
        assert block_present(block, commented, "g.c")

    def test_flagged_range_inside_a_block_comment_reads_the_same_on_both_sides(self) -> None:
        c = "/* old:\n   legacy_call(a, b);\n*/\nnew_call(a, b);\n"
        assert flagged_block(c, 2, 2, "x.c") == ""  # comment only: not tracked

    def test_sql_and_hash_comments(self) -> None:
        sql = "SELECT * FROM users\nWHERE id = ' || user_id || ';\n"
        block = flagged_block(sql, 2, 2, "q.sql")
        assert block_present(block, "-- the filter\n" + sql.replace("';", "'; -- fixme"), "q.sql")
        sh = "rm -rf $DIR/$NAME\n"
        assert block_present(
            flagged_block(sh, 1, 1, "a.sh"), "# careful\nrm -rf $DIR/$NAME  # x\n", "a.sh"
        )

    def test_unknown_type_strips_no_comments(self) -> None:
        text = "# not a comment in this format\nvalue = compute(x)\n"
        assert flagged_block(text, 1, 1, "data.weird").startswith("#notacomment")
