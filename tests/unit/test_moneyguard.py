"""Money and data-loss guard (ido.moneyguard): rules, engine, risk, eval runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ido.db.models import FindingSeverity
from ido.moneyguard import eval as mg_eval
from ido.moneyguard.guard import MoneyRisk, grade, new_side_text, run_moneyguard
from ido.moneyguard.rules import (
    RuleError,
    enclosing_scope,
    is_comment,
    load_rules,
    parse_rules,
    scan_text,
    statement,
)
from ido.review.diffmodel import parse_patch
from ido.static_analysis.models import StaticFinding, StaticReport

DATASET = Path(__file__).resolve().parents[2] / "eval" / "datasets" / "moneyguard"


def _added(path: str, text: str):
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return parse_patch(
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
        status="added",
        new_path=path,
    )


def _rule_doc(**over) -> dict:
    rule = {
        "id": "ido.money.x",
        "title": "t",
        "message": "m",
        "fix": "f",
        "match": "foo",
        "severity": "high",
        "category": "correctness",
    }
    rule.update(over)
    return {"rules": [rule]}


# -- rule file ---------------------------------------------------------------


class TestRuleFile:
    def test_bundled_rules_load_and_are_unique(self) -> None:
        rs = load_rules()
        ids = [r.id for r in rs.rules]
        assert len(ids) == len(set(ids)) >= 15
        assert rs.version == "rules-v2"
        assert all(r.id.startswith("ido.money.") for r in rs.rules)

    def test_every_rule_has_a_positive_eval_case(self) -> None:
        expected = {e.rule for c in mg_eval.load_cases(DATASET) for e in c.expect}
        # migration-type-change / set-not-null are the medium siblings of
        # rules that win on the same line; they are covered by unit tests below
        uncovered = {r.id for r in load_rules().rules} - expected
        assert uncovered <= {
            "ido.money.migration-type-change",
            "ido.money.migration-set-not-null",
        }

    def test_semgrep_glob_does_not_load_money_rules(self) -> None:
        from ido.static_analysis.semgrep import RULES_DIR

        assert not any("money" in p.name for p in RULES_DIR.glob("*.yml"))

    @pytest.mark.parametrize(
        ("doc", "msg"),
        [
            ({"nope": 1}, "top-level"),
            (_rule_doc(id="other.x"), "must be unique"),
            (_rule_doc(match="("), "bad regex"),
            (_rule_doc(severity="huge"), "unknown severity"),
            (_rule_doc(fix=""), "missing fix"),
            (_rule_doc(near_unless="x"), "pattern"),
        ],
    )
    def test_malformed_rules_are_rejected(self, doc: dict, msg: str) -> None:
        with pytest.raises(RuleError, match=msg):
            parse_rules(doc)

    def test_duplicate_ids_rejected(self) -> None:
        doc = _rule_doc()
        doc["rules"].append(dict(doc["rules"][0]))
        with pytest.raises(RuleError, match="unique"):
            parse_rules(doc)

    def test_paths_variants(self) -> None:
        rs = parse_rules(_rule_doc(paths="any", exclude_paths=r"vendor/"))
        r = rs.rules[0]
        assert r.applies_to("README.md")
        assert not r.applies_to("vendor/x.py")
        assert not r.applies_to("tests/test_x.py")  # tests always excluded
        custom = parse_rules(_rule_doc(paths=r"\.kt$")).rules[0]
        assert custom.applies_to("a/B.kt") and not custom.applies_to("a/b.py")


# -- engine helpers ------------------------------------------------------------


class TestEngineHelpers:
    def test_statement_joins_continuation_lines(self) -> None:
        lines = ["op.add_column(", '    "t",', "    sa.Column(nullable=False),", ")", "x = 1"]
        text, end = statement(lines, 0)
        assert end == 3 and "nullable=False" in text

    def test_statement_ignores_brackets_in_strings_and_comments(self) -> None:
        lines = ['s = "(" # (', "y = 2"]
        assert statement(lines, 0) == ('s = "(" # (', 0)

    def test_comments(self) -> None:
        assert is_comment("  # op.drop_column")
        assert is_comment("-- DROP TABLE x")
        assert is_comment("// x")
        assert not is_comment("op.drop_column('a', 'b')")

    @pytest.mark.parametrize(
        ("src", "idx", "name"),
        [
            ("def upgrade():\n    op.drop_column('a', 'b')\n", 1, "upgrade"),
            ("def downgrade():\n    if x:\n        op.drop_table('a')\n", 2, "downgrade"),
            ("exports.down = async function down(knex) {\n  dropTable();\n};\n", 1, "down"),
            (
                "class M {\n  public async down(q: QueryRunner): Promise<void> {\n"
                "    await q.dropTable('x');\n  }\n}\n",
                2,
                "down",
            ),
            ("op.drop_table('a')\n", 0, ""),
        ],
    )
    def test_enclosing_scope(self, src: str, idx: int, name: str) -> None:
        assert enclosing_scope(src.splitlines(), idx) == name

    def test_family_collapse_keeps_most_severe(self) -> None:
        src = "def upgrade():\n    op.alter_column('o', 'amount', type_=sa.Integer())\n"
        hits = scan_text("alembic/versions/x.py", src, None, load_rules())
        assert [h.rule.id for h in hits] == ["ido.money.migration-type-narrowing"]

    def test_type_change_medium_when_not_narrowing(self) -> None:
        src = "def upgrade():\n    op.alter_column('o', 'note', type_=sa.Text())\n"
        hits = scan_text("alembic/versions/x.py", src, None, load_rules())
        assert [(h.rule.id, h.rule.severity) for h in hits] == [
            ("ido.money.migration-type-change", FindingSeverity.medium)
        ]

    def test_set_not_null_needs_backfill(self) -> None:
        bad = "def upgrade():\n    op.alter_column('o', 'currency', nullable=False)\n"
        good = (
            "def upgrade():\n"
            "    op.execute(\"UPDATE o SET currency='INR' WHERE currency IS NULL\")\n"
            "    op.alter_column('o', 'currency', nullable=False)\n"
        )
        rs = load_rules()
        assert [h.rule.id for h in scan_text("alembic/versions/x.py", bad, None, rs)] == [
            "ido.money.migration-set-not-null"
        ]
        assert scan_text("alembic/versions/x.py", good, None, rs) == []

    def test_only_changed_lines_and_no_comments(self) -> None:
        src = "def upgrade():\n    # op.drop_column('a', 'b')\n    op.drop_column('a', 'c')\n"
        rs = load_rules()
        assert scan_text("alembic/versions/x.py", src, {2}, rs) == []
        assert [h.line for h in scan_text("alembic/versions/x.py", src, None, rs)] == [3]

    def test_once_per_file(self) -> None:
        src = (
            "import stripe\n@app.post('/stripe/webhook')\ndef stripe_webhook():\n    pass\n"
            "def other_webhook():\n    pass\n"
        )
        hits = scan_text("app/hooks.py", src, None, load_rules())
        assert [(h.rule.id, h.line) for h in hits] == [("ido.money.webhook-no-signature", 2)]


# -- guard + risk --------------------------------------------------------------


WEBHOOK = """import stripe
from flask import request


@app.post("/stripe/webhook")
def stripe_webhook():
    event = request.get_json()
    if event["type"] == "invoice.paid":
        mark_paid(event)
    return "", 200
"""

MIGRATION = """def upgrade():
    op.drop_column("users", "balance")


def downgrade():
    op.add_column("users", sa.Column("balance", sa.Numeric(), nullable=True))
"""


class TestGuard:
    def test_findings_are_static_findings_with_exact_lines(self) -> None:
        files = [_added("app/hooks.py", WEBHOOK), _added("alembic/versions/a1.py", MIGRATION)]
        contents = {"app/hooks.py": WEBHOOK, "alembic/versions/a1.py": MIGRATION}
        res = run_moneyguard(files, contents.__getitem__)
        got = sorted((f.file_path, f.line_start, f.rule_id) for f in res.findings)
        assert got == [
            ("alembic/versions/a1.py", 2, "ido.money.migration-drop-column"),
            ("app/hooks.py", 5, "ido.money.webhook-no-idempotency"),
            ("app/hooks.py", 5, "ido.money.webhook-no-signature"),
        ]
        assert all(f.tool == "moneyguard" and f.reportable for f in res.findings)
        assert "Fix:" in res.findings[0].message
        assert res.run.status == "ok" and res.run.raw_findings == 3
        # the webhook rules are MEDIUM confidence: candidates for the verifier,
        # so only the drop column (HIGH confidence) counts as a trusted finding
        assert [f.rule_id for f in res.findings if f.authoritative] == [
            "ido.money.migration-drop-column"
        ]
        assert res.risk.level == "high" and res.risk.high == 1 and res.risk.candidates == 2
        assert res.relevant

    def test_fetch_failure_falls_back_to_patch_text(self) -> None:
        def boom(_path: str) -> str:
            raise RuntimeError("404")

        res = run_moneyguard([_added("alembic/versions/a1.py", MIGRATION)], boom)
        assert [f.line_start for f in res.findings] == [2]

    def test_new_side_text_keeps_line_numbers(self) -> None:
        patch = (
            "--- a/m.sql\n+++ b/m.sql\n@@ -3,2 +3,3 @@\n keep\n-old\n"
            "+ALTER TABLE t DROP COLUMN c;\n"
            " tail\n"
        )
        fd = parse_patch(patch, new_path="db/migrations/m.sql")
        text = new_side_text(fd)
        assert text.splitlines()[3] == "ALTER TABLE t DROP COLUMN c;"
        res = run_moneyguard([fd], None)
        assert [(f.rule_id, f.line_start) for f in res.findings] == [
            ("ido.money.migration-drop-column", 4)
        ]

    def test_removed_and_irrelevant_files(self) -> None:
        removed = parse_patch(
            "--- a/m.sql\n+++ /dev/null\n@@ -1 +0,0 @@\n-DROP TABLE x;\n",
            status="removed",
            new_path="db/migrations/m.sql",
        )
        readme = _added("README.md", "Hello\n")
        res = run_moneyguard([removed, readme], None)
        assert res.findings == [] and res.risk.level == "none" and not res.relevant

    def test_money_code_without_findings_is_low(self) -> None:
        res = run_moneyguard([_added("app/pay.py", "def label(amount):\n    return str(amount)\n")])
        assert res.risk.level == "low" and res.findings == []

    def test_grade_medium_only_is_low(self) -> None:
        f = StaticFinding(
            tool="moneyguard",
            tool_version="v1",
            rule_id="ido.money.float-cents-truncation",
            title="Converting a float amount to minor units by truncation loses money",
            message="m",
            severity=FindingSeverity.medium,
            confidence="HIGH",
            category=load_rules().rules[0].category,
            file_path="a.py",
            line_start=3,
            line_end=3,
            in_hunk=True,
            on_changed_line=True,
        )
        risk = grade([f], ["a.py"])
        assert (risk.level, risk.high, risk.other) == ("low", 0, 1)
        assert "`a.py:3`" in risk.line()


class TestRiskLine:
    def test_lines(self) -> None:
        assert "NONE" in MoneyRisk().line()
        assert "no rule fired" in MoneyRisk(level="low", relevant_files=["a"]).line()
        many = MoneyRisk(level="high", high=4, reasons=["a", "b", "c", "d"])
        assert "(+1 more)" in many.line() and "4 money/data finding(s)" in many.line()

    def test_escalate_with_model(self) -> None:
        assert MoneyRisk().escalate_with_model(1, 0).level == "high"
        low = MoneyRisk().escalate_with_model(0, 2)
        assert low.level == "low" and "confirmed 2 finding(s)" in low.line()
        assert MoneyRisk(level="high").escalate_with_model(0, 1).level == "high"

    def test_static_report_money_line(self) -> None:
        report = StaticReport()
        assert report.money_line() == ""
        assert "money_risk" not in report.to_audit()
        report.money_risk = MoneyRisk(level="low", relevant_files=["a"])
        assert report.money_line().startswith("**Money/data risk: LOW**")
        assert report.money_line(model_high=1).startswith("**Money/data risk: HIGH**")
        assert report.to_audit()["money_risk"]["level"] == "low"

    def test_summary_renders_money_line(self) -> None:
        from ido.review.poster import format_summary

        kw = dict(
            postable=[],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v",
            model_id="m",
        )
        assert "Money/data" not in format_summary(**kw)  # type: ignore[arg-type]
        out = format_summary(money_line="**Money/data risk: HIGH** · x", **kw)  # type: ignore[arg-type]
        assert "**Money/data risk: HIGH**" in out


# -- model pass prompts ----------------------------------------------------------


class TestModelPass:
    def _ctx(self, money: bool):
        from ido.review.context import ReviewContext

        return ReviewContext(
            repo_full_name="o/r",
            pr_number=1,
            title="t",
            description="",
            head_sha="a" * 40,
            money_focus=money,
        )

    def test_reviewer_addendum_only_with_money_focus(self) -> None:
        from ido.review.agents import reviewer_system

        plain, v1 = reviewer_system(self._ctx(False), prompt="v2")
        money, v2 = reviewer_system(self._ctx(True), prompt="v2")
        assert "Money and data loss" not in plain
        assert "Money and data loss" in money and v2 == f"{v1}+money-v1"

    def test_money_specialist_prompt(self) -> None:
        from ido.llm.router import SPECIALIST_AGENT
        from ido.moneyguard.model import MONEY_FOCUS
        from ido.review.specialists import ROLE_PRIORITY, specialist_system

        system, _ = specialist_system("money", self._ctx(True))
        assert "Ido's money specialist" in system and MONEY_FOCUS in system
        assert "money" in ROLE_PRIORITY and SPECIALIST_AGENT["money"] == "security"

    def test_money_not_selectable_by_triage(self) -> None:
        from ido.llm.schema import SPECIALIST_ROLES

        assert "money" not in SPECIALIST_ROLES


# -- eval runner -----------------------------------------------------------------


class TestEval:
    def test_dataset_size_and_balance(self) -> None:
        cases = mg_eval.load_cases(DATASET)
        assert 30 <= len(cases) <= 120
        assert sum(c.label == "negative" for c in cases) >= 15

    def test_dataset_scores(self) -> None:
        _, summary = mg_eval.run_dataset(DATASET)
        assert summary["recall"] >= 0.95
        # review round 3: exceptions demote instead of suppressing, so a few
        # clean cases now carry a verifier candidate (n29, n35, n37) and two a
        # trusted finding Ted's rule keeps on purpose (n28 Decimal declared
        # outside the function, n34 a drop of a column another migration adds)
        assert summary["false_alarm_rate"] <= 0.15
        assert summary["trusted_false_alarm_cases"] <= 2
        assert summary["risk_accuracy"] >= 0.95

    def test_modified_file_case_only_scans_changed_lines(self) -> None:
        case = next(c for c in mg_eval.load_cases(DATASET) if c.changed)
        fd = mg_eval.case_patch(case)
        assert fd.status == "modified"
        assert fd.all_changed_new_lines() == {
            n for lo, hi in case.changed or [] for n in range(lo, hi + 1)
        }

    def test_summary_counts_misses_and_false_alarms(self, tmp_path: Path) -> None:
        (tmp_path / "files").mkdir()
        (tmp_path / "files" / "a.py").write_text("def upgrade():\n    pass\n")
        (tmp_path / "files" / "b.py").write_text("def upgrade():\n    op.drop_table('x')\n")
        (tmp_path / "cases.yml").write_text(
            "cases:\n"
            "  - {id: miss, label: positive, path: alembic/versions/a.py, file: files/a.py,"
            " risk: high, expect: [{rule: ido.money.migration-drop-table, line: 2}]}\n"
            "  - {id: fa, label: negative, path: alembic/versions/b.py, file: files/b.py,"
            " risk: low}\n"
        )
        _, s = mg_eval.run_dataset(tmp_path)
        assert s["recall"] == 0.0 and s["false_alarm_rate"] == 1.0
        assert {f["id"] for f in s["failures"]} == {"miss", "fa"}
        assert "FAIL miss" in mg_eval.render(s) and "RISK" in mg_eval.render(s)
        out = tmp_path / "out" / "s.json"
        code = mg_eval.main(["--dataset", str(tmp_path), "--json", str(out), "--min-recall", "0.5"])
        assert code == 1 and json.loads(out.read_text())["cases"] == 2
        assert mg_eval.main(["--dataset", str(tmp_path), "--max-false-alarm", "0.5"]) == 1
        assert mg_eval.main(["--dataset", str(tmp_path)]) == 0

    @pytest.mark.parametrize(
        ("body", "msg"),
        [
            ("  - {id: a, label: maybe, path: p.py, file: files/a.py}\n", "label"),
            (
                "  - {id: a, label: negative, path: p.py, file: files/a.py, "
                "expect: [{rule: r, line: 1}]}\n",
                "positives need",
            ),
            (
                "  - {id: a, label: negative, path: p.py, file: files/a.py}\n"
                "  - {id: a, label: negative, path: p.py, file: files/a.py}\n",
                "duplicate",
            ),
        ],
    )
    def test_bad_cases_rejected(self, tmp_path: Path, body: str, msg: str) -> None:
        (tmp_path / "files").mkdir()
        (tmp_path / "files" / "a.py").write_text("x = 1\n")
        (tmp_path / "cases.yml").write_text("cases:\n" + body)
        with pytest.raises(ValueError, match=msg):
            mg_eval.load_cases(tmp_path)


def test_holdout_set_is_reported_not_tuned() -> None:
    """The held-out set was written after the rules froze: these are its honest
    numbers (docs/moneyguard.md). A rule change that loses recall here, or
    starts flagging its clean cases, fails this test."""
    _, s = mg_eval.run_dataset(DATASET.parent / "moneyguard_holdout")
    assert s["cases"] == 10
    assert s["recall"] >= 0.7
    assert s["false_alarm_rate"] == 0.0
