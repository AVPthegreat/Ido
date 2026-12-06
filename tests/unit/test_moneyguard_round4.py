# ruff: noqa: E501  (embedded source snippets mirror real code lines)
"""Regression tests for the fourth review round of PR #41 (money and data-loss guard).

Ted's rule: an exception may DEMOTE a finding, never SUPPRESS it. Older code
still suppressed:

1. `skip_reason` (the chunker's "never reviewed" filter) hid a DROP TABLE in
   a migration with a `-- DO NOT EDIT` header or one added line over 1,000
   characters. Migrations and money files now ignore it; a changed line over
   2 KB is scanned in windows (migration) or counted as not checked.
2. `skip_scopes: reverse\\w*` hid a Django forward function named
   `reverse_legacy`. Now only the exact framework reverse step is skipped.
3. The repo check listed folders with no clock check and no folder cap.
4. Prisma's folder-per-migration layout always answered "no other migration
   names it". Now it is "cannot tell", so the hit stays HIGH.

The property test at the end runs a real drop or money bug under every
exception path the guard has and requires a finding (HIGH, or a demoted
MEDIUM) or, for a cost bound, the INCOMPLETE level: never nothing.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from ido.db.models import FindingSeverity
from ido.moneyguard import guard as guard_mod
from ido.moneyguard.created import DbObject
from ido.moneyguard.guard import repo_mentions, run_moneyguard
from ido.moneyguard.reverse import MAX_AST_CHARS, reverse_scopes
from ido.moneyguard.rules import (
    LONG_LINE_OVERLAP,
    MAX_LINE_CHARS,
    RuleError,
    load_rules,
    parse_rules,
    scan_text,
)
from ido.review.chunking import skip_reason
from ido.review.diffmodel import FileDiff, parse_patch

RULES = load_rules()
MIG = RULES.migration_paths
DROP_TABLE = "ido.money.migration-drop-table"
DROP_COL = "ido.money.migration-drop-column"


def _added(path: str, text: str) -> FileDiff:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return parse_patch(
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
        status="added",
        new_path=path,
    )


def _run(
    *files: tuple[str, str],
    repo: tuple[tuple[str, str], ...] = (),
    listing: bool = True,
    **kw: object,
) -> guard_mod.MoneyGuardResult:
    src = dict(repo) | dict(files)
    list_dir: Callable[[str], list[str]] | None = (
        (lambda d: [p for p in src if p.rpartition("/")[0] == d]) if listing else None
    )
    return run_moneyguard(
        [_added(p, t) for p, t in files],
        lambda p: src[p],
        list_dir=list_dir,
        **kw,  # type: ignore[arg-type]
    )


def _django(fn: str, stmt: str, operations: str | None = None) -> str:
    ops = operations if operations is not None else f"migrations.RunPython({fn})"
    return (
        "from django.db import migrations\n\n"
        f"def {fn}(apps, schema_editor):\n"
        f"    {stmt}\n\n"
        "class Migration(migrations.Migration):\n"
        f"    operations = [{ops}]\n"
    )


# -- 1. the probe cases ---------------------------------------------------------------


class TestProbeCases:
    """The final-check probes: each was risk NONE or LOW with no finding."""

    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                "app/migrations/0009_drop.py",
                _django("forwards", "schema_editor.execute('DROP TABLE payments')"),
            ),
            (
                "app/migrations/0009_drop.py",
                _django("reverse_legacy", "schema_editor.execute('DROP TABLE payments')"),
            ),
            ("db/0009_drop.sql", "-- DO NOT EDIT: managed by ops\nDROP TABLE payments;\n"),
            ("db/0010_drop.sql", "-- " + "x" * 1200 + "\nDROP TABLE payments;\n"),
        ],
        ids=["plain", "reverse_named", "donotedit", "longline"],
    )
    def test_probe_drop_is_high(self, path: str, text: str) -> None:
        res = run_moneyguard([_added(path, text)], lambda _p: text)
        assert res.risk.level == "high"
        assert [(f.rule_id, f.severity) for f in res.findings] == [
            (DROP_TABLE, FindingSeverity.high)
        ]

    def test_the_chunker_still_skips_those_files(self) -> None:
        """The guard's bypass is what changed, not the chunker."""
        assert skip_reason("db/0009_drop.sql", "+-- DO NOT EDIT\n+DROP TABLE p;\n")
        assert skip_reason("db/0010_drop.sql", "+-- " + "x" * 1200 + "\n")


# -- 2. skip_reason no longer hides migrations or money files ------------------------


class TestSkipReasonBypass:
    @pytest.mark.parametrize(
        "path",
        ["vendor/billing/payment.py", "static/payment.min.js", "api/payments_pb2.py"],
    )
    def test_money_file_the_chunker_skips_is_scanned(self, path: str) -> None:
        text = "def to_paise(price):\n    return Math.floor(price * 100) + int(price * 100)\n"
        res = run_moneyguard([_added(path, text)], lambda _p: text)
        assert [f.rule_id for f in res.findings] == ["ido.money.float-cents-truncation"]
        assert res.risk.level == "low"

    def test_skipped_non_money_file_stays_skipped(self) -> None:
        text = "const x = 1;\n"
        res = run_moneyguard([_added("static/app.min.js", text)], lambda _p: text)
        assert res.findings == [] and res.risk.level == "none"

    def test_lockfile_stays_skipped(self) -> None:
        text = '"stripe": "^14.0.0"\n'
        res = run_moneyguard([_added("package-lock.json", text)], lambda _p: text)
        assert res.risk.level == "none"

    def test_generated_django_header_is_scanned(self) -> None:
        text = "# Generated by Django 4.2 -- DO NOT EDIT\nfrom django.db import migrations\n\nclass Migration(migrations.Migration):\n    operations = [migrations.DeleteModel(name='Payment')]\n"
        res = _run(("shop/migrations/0007_auto.py", text))
        assert [f.rule_id for f in res.findings] == [DROP_TABLE]


# -- 3. long changed lines ------------------------------------------------------------


class TestLongLines:
    def test_drop_deep_inside_a_long_sql_line_is_found(self) -> None:
        line = "INSERT INTO log VALUES (1);" + " " * (3 * MAX_LINE_CHARS) + "DROP TABLE payments;"
        res = run_moneyguard([_added("db/0011.sql", line + "\n")], lambda _p: line + "\n")
        [f] = res.findings
        assert (f.rule_id, f.line_start, f.severity) == (DROP_TABLE, 1, FindingSeverity.high)
        assert "DROP TABLE payments" in f.evidence[0]
        assert res.risk.level == "high"

    @pytest.mark.parametrize("offset", [-12, -6, -1, 0, 1])
    def test_match_across_a_window_edge_is_found(self, offset: int) -> None:
        step = MAX_LINE_CHARS - LONG_LINE_OVERLAP
        edge = step * 2 + LONG_LINE_OVERLAP
        line = "x" * (edge + offset) + " DROP TABLE payments; " + "y" * MAX_LINE_CHARS
        hits = scan_text("db/0012.sql", line, None, RULES)
        assert [h.rule.id for h in hits] == [DROP_TABLE]

    def test_long_line_outside_a_migration_makes_the_level_incomplete(self) -> None:
        line = "price: float = 0.0" + " " * MAX_LINE_CHARS + "# pad"
        res = run_moneyguard([_added("app/billing.py", line + "\n")], lambda _p: line + "\n")
        assert res.findings == []
        assert res.risk.level == "incomplete" and res.risk.long_line_files == 1
        assert res.risk.not_checked == 1
        assert "changed lines over 2048 characters that were not checked" in res.risk.line()
        assert "not checked" in res.run.error
        assert res.risk.to_dict()["long_line_files"] == 1

    def test_long_line_is_reported_by_the_engine(self) -> None:
        out: list[int] = []
        text = "ok = 1\n" + "z" * (MAX_LINE_CHARS + 1) + "\n"
        assert scan_text("app/shop.py", text, None, RULES, long_lines=out) == []
        assert out == [2]

    def test_long_migration_line_is_bounded_in_time(self) -> None:
        line = ("DROP TABLE " + "a" * 80 + " ") * 4000  # ~370 KB, one line
        started = time.perf_counter()
        res = run_moneyguard([_added("db/0013.sql", line + "\n")], lambda _p: line + "\n")
        assert time.perf_counter() - started < 2.0
        assert [f.rule_id for f in res.findings] == [DROP_TABLE]


# -- 4. exact reverse steps -----------------------------------------------------------


class TestReverseScopes:
    def test_alembic_needs_upgrade_and_downgrade(self) -> None:
        text = "def upgrade():\n    pass\n\ndef downgrade():\n    op.drop_table('a')\n"
        assert reverse_scopes("alembic/versions/1.py", text).lines == {4, 5}
        alone = "def downgrade():\n    op.drop_table('a')\n"
        assert not reverse_scopes("alembic/versions/1.py", alone).lines

    def test_django_reverse_code_positional_and_keyword(self) -> None:
        text = (
            "def fwd(apps, se):\n    pass\n"
            "def back(apps, se):\n    pass\n"
            "def back2(apps, se):\n    pass\n"
            "ops = [migrations.RunPython(fwd, back), RunPython(code=fwd, reverse_code=back2)]\n"
        )
        rs = reverse_scopes("app/migrations/0001.py", text)
        assert rs.names == ("back", "back2") and rs.lines == {3, 4, 5, 6}

    @pytest.mark.parametrize(
        "text",
        [
            # also passed forward
            "def back(a, s):\n    pass\nops = [RunPython(back, back)]\n",
            "def back(a, s):\n    pass\nops = [RunPython(back), RunPython(lambda a, s: 1, back)]\n",
            # called by forward code
            "def back(a, s):\n    pass\ndef fwd(a, s):\n    back(a, s)\nops = [RunPython(fwd, back)]\n",
            # defined twice
            "def back(a, s):\n    pass\ndef back(a, s):\n    pass\nops = [RunPython(fwd, back)]\n",
            # not a plain name
            "ops = [RunPython(fwd, RunPython.noop)]\n",
            # unparsable
            "def back(a, s):\n    pass\nops = [RunPython(fwd, back)\n",
        ],
    )
    def test_django_ambiguous_means_not_reverse(self, text: str) -> None:
        assert not reverse_scopes("app/migrations/0001.py", text).lines

    def test_huge_python_file_is_not_parsed(self) -> None:
        text = "def upgrade():\n    pass\ndef downgrade():\n    pass\n" + "#\n" * MAX_AST_CHARS
        assert not reverse_scopes("alembic/versions/1.py", text).lines

    def test_name_patterns_are_refused(self) -> None:
        doc = {
            "rules": [
                {
                    "id": "ido.money.x",
                    "title": "t",
                    "message": "m",
                    "fix": "f",
                    "match": "DROP",
                    "severity": "high",
                    "category": "correctness",
                    "skip_scopes": "^(downgrade|reverse\\w*)$",
                }
            ]
        }
        with pytest.raises(RuleError, match="migration_reverse"):
            parse_rules(doc)
        doc["rules"][0]["skip_scopes"] = "migration_reverse"  # type: ignore[index]
        assert parse_rules(doc).rules[0].skip_reverse

    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                "alembic/versions/0003.py",
                "def upgrade():\n    op.create_table('payments')\n\ndef downgrade():\n    op.drop_table('payments')\n",
            ),
            (
                "app/migrations/0003.py",
                _django(
                    "undo",
                    "schema_editor.execute('DROP TABLE payments')",
                    "migrations.RunPython(forwards, reverse_code=undo)",
                ),
            ),
            (
                "db/migrations/20240101_x.js",
                "exports.up = function (knex) {\n  return knex.schema.createTable('payments', (t) => {});\n};\n\nexports.down = function (knex) {\n  return knex.schema.dropTable('payments');\n};\n",
            ),
            (
                "db/migrations/20240101_x.ts",
                "export async function up(knex: Knex) {\n  await knex.schema.createTable('payments', () => {});\n}\n\nexport async function down(knex: Knex) {\n  await knex.schema.dropTable('payments');\n}\n",
            ),
            (
                "migrations/20240101-x.js",
                "module.exports = {\n  async up(queryInterface) {\n    await queryInterface.createTable('payments', {});\n  },\n  async down(queryInterface) {\n    await queryInterface.dropTable('payments');\n  },\n};\n",
            ),
            (
                "db/migrate/20240101_x.rb",
                "class AddPayments < ActiveRecord::Migration[7.1]\n  def up\n    create_table :payments\n  end\n\n  def down\n    drop_table :payments\n  end\nend\n",
            ),
        ],
        ids=["alembic", "django", "knex", "knex-ts", "sequelize", "rails"],
    )
    def test_real_reverse_steps_are_still_skipped(self, path: str, text: str) -> None:
        res = _run((path, text))
        assert [f for f in res.findings if f.reportable and f.rule_id == DROP_TABLE] == []


# -- 5. the repo check: clock, folder cap, Prisma -------------------------------------


class TestRepoCheckBounds:
    def _base(self, **kw: object) -> dict[str, object]:
        base: dict[str, object] = {
            "list_dir": lambda _d: ["migrations/0001.py"],
            "fetch": lambda _p: "nothing here",
            "migration_paths": MIG,
            "deadline": time.monotonic() + 60,
            "clock": time.monotonic,
            "listings": {},
            "texts": {},
        }
        base.update(kw)
        return base

    def test_clock_is_checked_before_listing(self) -> None:
        calls: list[str] = []

        def lst(d: str) -> list[str]:
            calls.append(d)
            return []

        base = self._base(list_dir=lst, deadline=time.monotonic() - 1)
        assert repo_mentions("migrations/0002.py", DbObject(None, "p"), **base) is None  # type: ignore[arg-type]
        assert calls == []

    def test_folder_cap(self) -> None:
        listings: dict[str, list[str] | None] = {f"f{i}": [] for i in range(3)}
        base = self._base(listings=listings, max_folders=3)
        assert repo_mentions("migrations/0002.py", DbObject(None, "p"), **base) is None  # type: ignore[arg-type]
        # a folder already listed is still answered from the cache
        listings["migrations"] = ["migrations/0001.py"]
        assert repo_mentions("migrations/0002.py", DbObject(None, "p"), **base) is False  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "path",
        [
            "prisma/migrations/20240101_init/migration.sql",
            "migrations/2024-01-01-000000_init/up.sql",
        ],
    )
    def test_folder_per_migration_cannot_tell(self, path: str) -> None:
        base = self._base(list_dir=lambda _d: [path])
        assert repo_mentions(path, DbObject(None, "p"), **base) is None  # type: ignore[arg-type]

    def test_prisma_create_then_drop_stays_high(self) -> None:
        sql = 'CREATE TABLE "scratch" (id int);\nDROP TABLE "scratch";\n'
        res = _run(("prisma/migrations/20240101_x/migration.sql", sql))
        [f] = [f for f in res.findings if f.reportable]
        assert f.severity == FindingSeverity.high and not f.needs_verifier
        assert res.risk.demoted == 0

    def test_run_lists_at_most_the_cap_and_keeps_the_rest_high(self) -> None:
        text = 'def upgrade():\n    op.create_table("scratch", sa.Column("id", sa.Integer))\n    op.drop_table("scratch")\n'
        files = [_added(f"svc{i}/alembic/versions/0001.py", text) for i in range(5)]
        calls: list[str] = []

        def lst(d: str) -> list[str]:
            calls.append(d)
            return [d + "/0001.py"]

        res = run_moneyguard(files, lambda _p: text, list_dir=lst, max_repo_folders=3)
        assert len(calls) == 3
        sev = sorted(f.severity.value for f in res.findings if f.reportable)
        assert sev == ["high", "high", "medium", "medium", "medium"]
        assert res.risk.level == "high"

    def test_slow_listing_past_the_deadline_stops_the_next_one(self) -> None:
        # the scan itself reads time.monotonic(), so the fake clock starts there
        now = [time.monotonic()]
        text = 'def upgrade():\n    op.create_table("scratch", sa.Column("id", sa.Integer))\n    op.drop_table("scratch")\n'
        files = [_added(f"svc{i}/alembic/versions/0001.py", text) for i in range(2)]
        calls: list[str] = []

        def lst(d: str) -> list[str]:
            calls.append(d)
            now[0] += 100.0  # the listing took the rest of the budget
            return [d + "/0001.py"]

        res = run_moneyguard(
            files, lambda _p: text, list_dir=lst, clock=lambda: now[0], time_budget_s=5
        )
        assert len(calls) == 1
        assert sorted(f.severity.value for f in res.findings) == ["high", "medium"]


# -- 6. the property: every exception path still produces a finding -------------------


@dataclass
class Case:
    exception: str  # the exception path this case runs under
    files: tuple[tuple[str, str], ...]
    rule: str | None  # the rule that must still report (None: INCOMPLETE expected)
    kw: dict[str, object] = field(default_factory=dict)
    repo: tuple[tuple[str, str], ...] = ()
    listing: bool = True
    # "cannot tell" paths of the repo check: the hit must stay HIGH, not demoted
    must_stay_high: bool = False
    # a fresh fake clock per run (the clocks count their calls)
    clock: Callable[[], Callable[[], float]] | None = None


_REVERSE_STMTS = {
    "ido.money.migration-drop-column": 'op.drop_column("payments", "amount")',
    "ido.money.migration-drop-table": 'schema_editor.execute("DROP TABLE payments")',
    "ido.money.migration-rename": 'op.rename_table("payments", "payments_old")',
    "ido.money.migration-type-narrowing": 'op.alter_column("payments", "amount", type_=sa.Integer)',
    "ido.money.migration-type-change": 'op.alter_column("payments", "note", type_=sa.Text)',
    "ido.money.migration-not-null-no-default": 'op.add_column("payments", sa.Column("fee", sa.Integer, nullable=False))',
    "ido.money.migration-set-not-null": 'op.alter_column("payments", "fee", nullable=False)',
}
_CREATE_DROP = 'def upgrade():\n    op.create_table("scratch", sa.Column("id", sa.Integer))\n    op.drop_table("scratch")\n'


def _late_clock(after: int) -> Callable[[], float]:
    """The real monotonic clock for the first `after` calls (the scan reads
    time.monotonic() too), then 1,000 s later: the budget runs out just
    before the repo check."""
    calls = [0]

    def clock() -> float:
        calls[0] += 1
        return time.monotonic() + (1000.0 if calls[0] > after else 0.0)

    return clock


def _slow_clock() -> Callable[[], float]:
    t = [0.0]

    def clock() -> float:
        t[0] += 10.0
        return t[0]

    return clock


def _cases() -> list[Case]:
    cases: list[Case] = []
    # skip_scopes: a function NAMED like a reverse step that runs forward
    for rule in RULES.rules:
        if not rule.skip_reverse:
            continue
        stmt = _REVERSE_STMTS[rule.id]
        for name in ("reverse_legacy", "backwards", "rollback", "revert", "down", "downgrade"):
            cases.append(
                Case(
                    f"skip_reverse:{rule.id}",
                    ((f"app/migrations/0009_{name}.py", _django(name, stmt)),),
                    rule.id,
                )
            )
    # Alembic downgrade with no upgrade, JS/Ruby `down` with no `up`, nested down
    cases += [
        Case(
            f"skip_reverse:{DROP_TABLE}",
            (("alembic/versions/0004.py", "def downgrade():\n    op.drop_table('payments')\n"),),
            DROP_TABLE,
        ),
        Case(
            f"skip_reverse:{DROP_TABLE}",
            (
                (
                    "db/migrations/1_x.js",
                    "exports.down = function (knex) {\n  return knex.schema.dropTable('payments');\n};\n",
                ),
            ),
            DROP_TABLE,
        ),
        Case(
            f"skip_reverse:{DROP_TABLE}",
            (
                (
                    "db/migrations/1_x.js",
                    "exports.up = async function (knex) {\n  function cleanup() {\n    const down = async (k) => 1;\n  }\n  await knex.schema.dropTable('payments');\n};\nexports.down = async () => {};\n",
                ),
            ),
            DROP_TABLE,
        ),
        Case(
            f"skip_reverse:{DROP_TABLE}",
            (
                (
                    "db/migrate/1_x.rb",
                    "class X < ActiveRecord::Migration[7.1]\n  def down\n    drop_table :payments\n  end\nend\n",
                ),
            ),
            DROP_TABLE,
        ),
    ]
    # demote_unless: every entry of every rule
    cases += [
        Case(
            "demote:ido.money.charge-retry-no-idempotency-key:0",
            (
                (
                    "shop/pay.py",
                    'import razorpay\ndef create_order(o):\n    for attempt in range(3):\n        client.order.create({"amount": o.paise, "currency": "INR", "receipt": f"o-{o.id}"})\n',
                ),
            ),
            "ido.money.charge-retry-no-idempotency-key",
        ),
        Case(
            "demote:ido.money.float-cents-truncation:0",
            (
                (
                    "shop/p.py",
                    "from decimal import Decimal\ndef to_paise(raw):\n    price = Decimal(raw)\n    return int(price * 100)\n",
                ),
            ),
            "ido.money.float-cents-truncation",
        ),
        Case(
            "demote:ido.money.float-rounding:0",
            (
                (
                    "shop/g.py",
                    "from decimal import Decimal\ndef gst(subtotal):\n    x = Decimal(1)\n    return round(subtotal * 0.18, 2)\n",
                ),
            ),
            "ido.money.float-rounding",
        ),
    ]
    # same-migration creation demotion, and every "cannot tell" of the repo check
    cases += [
        Case("created_same_migration", (("alembic/versions/0001.py", _CREATE_DROP),), DROP_TABLE),
        Case(
            "repo:no_listing",
            (("alembic/versions/0001.py", _CREATE_DROP),),
            DROP_TABLE,
            listing=False,
            must_stay_high=True,
        ),
        Case(
            "repo:other_migration_names_it",
            (("alembic/versions/0002.py", _CREATE_DROP),),
            DROP_TABLE,
            repo=(("alembic/versions/0001.py", "op.create_table('scratch')"),),
            must_stay_high=True,
        ),
        Case(
            "repo:folder_cap",
            (("alembic/versions/0001.py", _CREATE_DROP),),
            DROP_TABLE,
            kw={"max_repo_folders": 0},
            must_stay_high=True,
        ),
        Case(
            "repo:deadline",
            (("alembic/versions/0001.py", _CREATE_DROP),),
            DROP_TABLE,
            kw={"time_budget_s": 25.0},
            clock=lambda: _late_clock(after=2),
            must_stay_high=True,
        ),
        Case(
            "repo:folder_per_migration",
            (
                (
                    "prisma/migrations/1_x/migration.sql",
                    'CREATE TABLE "s" (id int);\nDROP TABLE "s";\n',
                ),
            ),
            DROP_TABLE,
            must_stay_high=True,
        ),
        Case(
            "repo:folder_per_migration",
            (("migrations/2024-01-01_x/up.sql", "CREATE TABLE s (id int);\nDROP TABLE s;\n"),),
            DROP_TABLE,
            must_stay_high=True,
        ),
    ]
    # skip_reason: every kind of "the chunker never reviews this file"
    cases += [
        Case(
            "skip_reason:generated",
            (("db/0009.sql", "-- DO NOT EDIT\nDROP TABLE payments;\n"),),
            DROP_TABLE,
        ),
        Case(
            "skip_reason:generated",
            (("db/0009.sql", "-- @generated\nDROP TABLE payments;\n"),),
            DROP_TABLE,
        ),
        Case(
            "skip_reason:generated",
            (
                (
                    "shop/billing.py",
                    "# auto-generated\ndef f(price):\n    return int(price * 100)\n",
                ),
            ),
            "ido.money.float-cents-truncation",
        ),
        Case(
            "skip_reason:minified",
            (("db/0010.sql", "-- " + "x" * 1200 + "\nDROP TABLE payments;\n"),),
            DROP_TABLE,
        ),
        Case(
            "skip_reason:minified",
            (("shop/payment.js", "// " + "x" * 1200 + "\nconst c = Math.floor(price * 100);\n"),),
            "ido.money.float-cents-truncation",
        ),
        Case(
            "skip_reason:vendored",
            (
                (
                    "vendor/app/migrations/0001.py",
                    "def upgrade():\n    op.drop_column('payments', 'amount')\n",
                ),
            ),
            DROP_COL,
        ),
        Case(
            "skip_reason:vendored",
            (("node_modules/shop/payment.js", "const c = Math.floor(price * 100);\n"),),
            "ido.money.float-cents-truncation",
        ),
        Case(
            "skip_reason:glob",
            (("static/payment.min.js", "const c = Math.floor(price * 100);\n"),),
            "ido.money.float-cents-truncation",
        ),
        Case(
            "skip_reason:glob",
            (("db/migrations/0001_pb2.py", "def upgrade():\n    op.drop_table('payments')\n"),),
            DROP_TABLE,
        ),
    ]
    # long changed lines: windows in a migration, INCOMPLETE elsewhere
    cases += [
        Case(
            "long_line",
            (("db/0011.sql", "SELECT 1;" + " " * 5000 + "DROP TABLE payments;\n"),),
            DROP_TABLE,
        ),
        Case(
            "long_line",
            (
                (
                    "shop/billing.py",
                    "def f(price):\n    return int(price * 100)" + " " * 3000 + "# x\n",
                ),
            ),
            None,
        ),
        # cost bounds (no finding, but never none/low)
        Case(
            "too_big",
            (("db/0012.sql", "DROP TABLE payments;\n" + "-- pad\n" * 200),),
            None,
            kw={"max_file_bytes": 500},
        ),
        Case(
            "time_budget",
            (("db/0013.sql", "DROP TABLE payments;\n"),),
            None,
            kw={"time_budget_s": 1.0},
            clock=_slow_clock,
        ),
    ]
    return cases


CASES = _cases()


def _exception_paths() -> set[str]:
    """Every exception path the guard has: one per demote entry and per
    skip_scopes rule (read from the rule file, so a new exception without a
    case fails below), plus the guard's own."""
    paths = {
        "created_same_migration",
        "repo:no_listing",
        "repo:other_migration_names_it",
        "repo:folder_cap",
        "repo:deadline",
        "repo:folder_per_migration",
        "skip_reason:generated",
        "skip_reason:minified",
        "skip_reason:vendored",
        "skip_reason:glob",
        "long_line",
        "too_big",
        "time_budget",
    }
    for rule in RULES.rules:
        if rule.skip_reverse:
            paths.add(f"skip_reverse:{rule.id}")
        for i, _ in enumerate(rule.demote_unless):
            paths.add(f"demote:{rule.id}:{i}")
    return paths


def test_every_exception_path_has_a_case() -> None:
    assert _exception_paths() <= {c.exception for c in CASES}


@pytest.mark.parametrize(
    "case", CASES, ids=[f"{c.exception}|{c.files[0][0]}|{i}" for i, c in enumerate(CASES)]
)
def test_a_real_bug_under_any_exception_still_reports(case: Case) -> None:
    """The property: never nothing. A finding of the rule at HIGH (or
    critical), or demoted to MEDIUM; for a cost bound, the INCOMPLETE level."""
    kw = dict(case.kw)
    if case.clock is not None:
        kw["clock"] = case.clock()
    res = _run(*case.files, repo=case.repo, listing=case.listing, **kw)
    assert res.risk.level != "none"
    if case.rule is None:
        assert res.risk.level in ("incomplete", "high"), res.risk.line()
        assert res.risk.not_checked >= 1
        return
    hits = [f for f in res.findings if f.reportable and f.rule_id == case.rule]
    assert hits, f"{case.exception}: nothing reported ({res.risk.line()})"
    rule = RULES.by_id(case.rule)
    for f in hits:
        if case.must_stay_high:
            assert "Demoted to the verifier" not in f.message and not f.needs_verifier
        if "Demoted to the verifier" in f.message:
            assert f.severity == FindingSeverity.medium and f.needs_verifier
        else:
            assert f.severity == rule.severity
