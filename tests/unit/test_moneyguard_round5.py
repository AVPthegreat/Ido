# ruff: noqa: E501  (embedded source snippets mirror real code lines)
"""Regression tests for the fifth review round of PR #41 (money and data-loss guard).

1. MEDIUM: a drop inside a "reverse" step that the forward step actually runs
   got risk LOW and no finding (`upgrade = downgrade`, `for f in
   (downgrade,): f()`, `RunPython(functools.partial(f), f)`, `g = f;
   RunPython(g, f)`, `exports.up = exports.down`, Rails `def up; down; end`).
   Now a function is reverse-only when its name is referenced nowhere in the
   file except its own definition and the framework's reverse slot, and the
   forward name is never rebound.
2. LOW: migrations were found by path only. Content markers (Alembic, Django,
   Knex, Rails, Liquibase, goose) and the Flyway `V<n>__*.sql` name now make a
   file a migration whatever its folder.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from ido.db.models import FindingSeverity
from ido.moneyguard import codeview
from ido.moneyguard import guard as guard_mod
from ido.moneyguard.created import DbObject
from ido.moneyguard.guard import repo_mentions, run_moneyguard
from ido.moneyguard.reverse import reverse_scopes
from ido.moneyguard.rules import RuleError, load_rules, parse_rules
from ido.review.diffmodel import FileDiff, parse_patch

RULES = load_rules()
MIG = RULES.migration_paths
DROP_TABLE = "ido.money.migration-drop-table"
AL = "from alembic import op\n"


def _added(path: str, text: str) -> FileDiff:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return parse_patch(
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
        status="added",
        new_path=path,
    )


def _run(
    *files: tuple[str, str], repo: tuple[tuple[str, str], ...] = ()
) -> guard_mod.MoneyGuardResult:
    src = dict(repo) | dict(files)
    list_dir: Callable[[str], list[str]] = lambda d: [  # noqa: E731
        p for p in src if p.rpartition("/")[0] == d
    ]
    return run_moneyguard(
        [_added(p, t) for p, t in files],
        lambda p: src[p],
        list_dir=list_dir,
    )


def _high_drops(res: guard_mod.MoneyGuardResult) -> list[object]:
    return [
        f
        for f in res.findings
        if f.reportable
        and f.rule_id == DROP_TABLE
        and f.severity in (FindingSeverity.high, FindingSeverity.critical)
        and not f.needs_verifier
    ]


# -- 1. a reverse step the forward step runs is NOT reverse ---------------------------

FORWARD_RUNS_REVERSE = {
    "alembic_rebind_upgrade": (
        "alembic/versions/0009_x.py",
        AL
        + "def upgrade():\n    pass\n\ndef downgrade():\n    op.drop_table('payments')\n\nupgrade = downgrade\n",
    ),
    "alembic_loop": (
        "alembic/versions/0009_x.py",
        AL
        + "def upgrade():\n    for f in (downgrade,):\n        f()\n\ndef downgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_call": (
        "alembic/versions/0009_x.py",
        AL + "def upgrade():\n    downgrade()\n\ndef downgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_module_attr": (
        "alembic/versions/0009_x.py",
        AL
        + "import sys\ndef upgrade():\n    sys.modules[__name__].downgrade()\n\ndef downgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_getattr_string": (
        "alembic/versions/0009_x.py",
        AL
        + "def upgrade():\n    globals()['downgrade']()\n\ndef downgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_import_as_upgrade": (
        "alembic/versions/0009_x.py",
        AL
        + "from helpers import drop as upgrade\ndef upgrade():\n    pass\n\ndef downgrade():\n    op.drop_table('payments')\n",
    ),
    "django_partial": (
        "app/migrations/0009_x.py",
        "import functools\nfrom django.db import migrations\n\ndef f(apps, se):\n    se.execute('DROP TABLE payments')\n\nclass Migration(migrations.Migration):\n    operations = [migrations.RunPython(functools.partial(f), f)]\n",
    ),
    "django_alias": (
        "app/migrations/0009_x.py",
        "from django.db import migrations\n\ndef f(apps, se):\n    se.execute('DROP TABLE payments')\ng = f\nclass Migration(migrations.Migration):\n    operations = [migrations.RunPython(g, f)]\n",
    ),
    "django_starred_forward": (
        "app/migrations/0009_x.py",
        "from django.db import migrations\n\ndef noop(a, s):\n    pass\ndef f(apps, se):\n    se.execute('DROP TABLE payments')\nclass Migration(migrations.Migration):\n    operations = [migrations.RunPython(noop, f), migrations.RunPython(*[f])]\n",
    ),
    "django_decorated_reverse": (
        "app/migrations/0009_x.py",
        "from django.db import migrations\n\n@register\ndef f(apps, se):\n    se.execute('DROP TABLE payments')\nclass Migration(migrations.Migration):\n    operations = [migrations.RunPython(migrations.RunPython.noop, f)]\n",
    ),
    "knex_alias": (
        "migrations/0009_x.js",
        "exports.down = function (knex) {\n  return knex.schema.dropTable('payments');\n};\nexports.up = exports.down;\n",
    ),
    "knex_up_calls_down": (
        "migrations/0009_x.js",
        "exports.down = async (knex) => {\n  await knex.schema.dropTable('payments');\n};\nexports.up = (knex) => exports.down(knex);\n",
    ),
    "knex_bracket_string": (
        "migrations/0009_x.js",
        "exports.down = async (knex) => {\n  await knex.schema.dropTable('payments');\n};\nexports.up = exports['down'];\n",
    ),
    "knex_up_rebound": (
        "migrations/0009_x.js",
        "exports.up = async (knex) => {};\nexports.down = async (knex) => {\n  await knex.schema.dropTable('payments');\n};\nexports.up = drop;\n",
    ),
    "rails_up_calls_down": (
        "db/migrate/0009_x.rb",
        "class X < ActiveRecord::Migration[7.0]\n  def up\n    down\n  end\n  def down\n    drop_table :payments\n  end\nend\n",
    ),
    "rails_alias": (
        "db/migrate/0009_x.rb",
        "class X < ActiveRecord::Migration[7.0]\n  def up\n  end\n  def down\n    drop_table :payments\n  end\n  alias_method :up, :down\nend\n",
    ),
}


class TestReverseStepRunsForward:
    @pytest.mark.parametrize(
        ("path", "text"), list(FORWARD_RUNS_REVERSE.values()), ids=list(FORWARD_RUNS_REVERSE)
    )
    def test_drop_is_high(self, path: str, text: str) -> None:
        res = _run((path, text))
        assert _high_drops(res), res.findings
        assert res.risk.level == "high"

    @pytest.mark.parametrize(
        ("path", "text"), list(FORWARD_RUNS_REVERSE.values()), ids=list(FORWARD_RUNS_REVERSE)
    )
    def test_no_reverse_scope(self, path: str, text: str) -> None:
        rs = reverse_scopes(path, text)
        assert not rs.lines and rs.header is None and rs.names == ()


class TestRealReverseStepsStillSkipped:
    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                "migrations/20240101_x.js",
                "exports.up = async function up(knex) {\n  await knex.schema.createTable('payments', (t) => {});\n};\n\nexports.down = async function down(knex) {\n  await knex.schema.dropTable('payments');\n};\n",
            ),
            (
                "migrations/20240101_y.js",
                "// up creates, down drops (comments never count)\nexports.up = (knex) => {\n  return knex.schema.createTable('payments', () => {});\n};\n/* down: undo */\nexports.down = (knex) => {\n  return knex.schema.dropTable('payments');\n};\n",
            ),
            (
                "alembic/versions/0003.py",
                AL
                + '"""down-grade notes: the word downgrade in a docstring is fine."""\ndef upgrade():\n    op.create_table("payments")\n\ndef downgrade():\n    op.drop_table("payments")\n',
            ),
            (
                "app/migrations/0003.py",
                "from django.db import migrations\n\ndef fwd(a, s):\n    pass\n\ndef back(apps, se):\n    se.execute('DROP TABLE payments')\n\nclass Migration(migrations.Migration):\n    operations = [migrations.RunPython(fwd, back), migrations.RunPython(fwd, reverse_code=back)]\n",
            ),
            (
                "db/migrate/20240101_x.rb",
                "class AddPayments < ActiveRecord::Migration[7.1]\n  # up / down\n  def up\n    create_table :payments\n  end\n\n  def down\n    drop_table :payments\n  end\nend\n",
            ),
        ],
        ids=[
            "knex-named-fn-expr",
            "knex-comment",
            "alembic-docstring",
            "django-two-slots",
            "rails-comment",
        ],
    )
    def test_skipped(self, path: str, text: str) -> None:
        res = _run((path, text))
        assert [f for f in res.findings if f.reportable and f.rule_id == DROP_TABLE] == []

    def test_up_and_down_on_one_line_is_not_reverse(self) -> None:
        text = "exports.down = (k) => k.schema.dropTable('p'); exports.up = exports.down;\n"
        assert reverse_scopes("migrations/1.js", text).header is None


def test_codeview_comments_only_keeps_strings() -> None:
    src = "x = 'down'  # down\n"
    out = codeview.strip(src, "a.py", comments_only=True)
    assert out.startswith("x = 'down'") and "#" not in out and len(out) == len(src)


# -- 2. migrations by content -----------------------------------------------------------

MARKED = {
    "alembic_import": (
        "db/changes/0009_x.py",
        AL + "def upgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_import_list": (
        "db/changes/0009_x.py",
        "from alembic import context, op\ndef upgrade():\n    op.drop_table('payments')\n",
    ),
    "alembic_op_only": ("schema/0009_x.py", "def upgrade():\n    op.drop_table('payments')\n"),
    "django": (
        "src/schema_changes/0009_x.py",
        "from django.db import migrations\n\nclass Migration(migrations.Migration):\n    operations = [migrations.DeleteModel('Payment')]\n",
    ),
    "knex": (
        "db/schema_changes/0009.js",
        "exports.up = (knex) => knex.schema.dropTable('payments');\n",
    ),
    "rails": (
        "db/changes/0009_x.rb",
        "class X < ActiveRecord::Migration[7.0]\n  def change\n    drop_table :payments\n  end\nend\n",
    ),
    "liquibase_xml": (
        "db/changelog/0009.xml",
        "<databaseChangeLog><changeSet id='9' author='a'><dropTable tableName='payments'/></changeSet></databaseChangeLog>\n",
    ),
    "liquibase_yaml": (
        "db/changelog/0009.yaml",
        "databaseChangeLog:\n  - changeSet:\n      id: 9\n      changes:\n        - dropTable:\n            tableName: payments\n",
    ),
    "liquibase_json": (
        "db/changelog/0009.json",
        '{"databaseChangeLog": [{"changeSet": {"id": "9", "changes": [\n  {"dropTable": {"tableName": "payments"}}\n]}}]}\n',
    ),
    "goose_go": (
        "db/schema/0009_drop.go",
        'package m\nfunc init() {\n\tgoose.AddMigration(up, down)\n}\nfunc up(tx *sql.Tx) error {\n\t_, err := tx.Exec("DROP TABLE payments")\n\treturn err\n}\n',
    ),
    "flyway": ("db/V9__drop.sql", "DROP TABLE accounts;\n"),
}


class TestMigrationByContent:
    @pytest.mark.parametrize(("path", "text"), list(MARKED.values()), ids=list(MARKED))
    def test_drop_is_high(self, path: str, text: str) -> None:
        assert RULES.is_migration(path, text)
        res = _run((path, text))
        assert _high_drops(res), res.findings
        assert path in res.risk.relevant_files

    @pytest.mark.parametrize(
        "path", ["db/V9__drop.sql", "V1_2__add.sql", "a/V3.1__x.sql", "db/flyway/V10__y.sql"]
    )
    def test_flyway_name(self, path: str) -> None:
        assert MIG.search(path)

    def test_goose_sql_marker(self) -> None:
        assert RULES.is_migration("db/0009.up", "-- +goose Up\nDROP TABLE payments;\n")

    @pytest.mark.parametrize(
        "text",
        [
            "exports.up = () => 1;\n",  # Knex needs both markers
            "const t = knex.schema;\n",
            "def settle(amount):\n    return amount\n",
            "# see the alembic docs\nimport op_helpers\n",
        ],
    )
    def test_unmarked_code_is_not_a_migration(self, text: str) -> None:
        assert not RULES.is_migration("app/ledger.py", text)

    def test_marker_outside_the_hunk(self) -> None:
        # a changelog edited far below its header: the patch has no marker,
        # the head file does
        path = "db/changelog/master.xml"
        head = (
            "<databaseChangeLog>\n"
            + "<!-- x -->\n" * 20
            + "<changeSet id='9' author='a'>\n  <dropTable tableName='payments'/>\n</changeSet>\n</databaseChangeLog>\n"
        )
        patch = parse_patch(
            f"--- a/{path}\n+++ b/{path}\n@@ -21,2 +21,4 @@\n <!-- x -->\n+<changeSet id='9' author='a'>\n+  <dropTable tableName='payments'/>\n+</changeSet>\n </databaseChangeLog>\n",
            status="modified",
            new_path=path,
        )
        res = run_moneyguard([patch], lambda _p: head)
        assert _high_drops(res), res.findings

    def test_lockfile_with_marker_text_is_skipped(self) -> None:
        text = "op.drop_table('users')\n"
        res = run_moneyguard([_added("package-lock.json", text)], lambda _p: text)
        assert res.findings == [] and res.risk.level == "none"

    def test_markers_are_validated(self) -> None:
        doc: dict[str, object] = {"defaults": {"migration_markers": "x"}, "rules": []}
        with pytest.raises(RuleError, match="migration_markers"):
            parse_rules(doc)
        doc = {"defaults": {"migration_markers": [[]]}, "rules": []}
        with pytest.raises(RuleError, match="migration marker"):
            parse_rules(doc)
        rs = parse_rules({"defaults": {"migration_markers": [["a1", "b2"]]}, "rules": []})
        assert rs.is_migration("x.txt", "a1 b2") and not rs.is_migration("x.txt", "a1")

    def test_applies_to_is_migration_only_widens_migration_rules(self) -> None:
        drop = RULES.by_id(DROP_TABLE)
        assert not drop.applies_to("db/changes/1.py")
        assert drop.applies_to("db/changes/1.py", is_migration=True)
        assert not drop.applies_to("tests/1.py", is_migration=True)  # tests stay excluded
        floats = RULES.by_id("ido.money.float-for-money")
        assert not floats.applies_to("db/changelog/1.xml", is_migration=True)


class TestRepoCheckForContentMigrations:
    """A migration found by content: its siblings are read whatever their names."""

    def _base(self, listing: list[str], texts: dict[str, str]) -> dict[str, object]:
        return {
            "list_dir": lambda _d: listing,
            "fetch": lambda p: texts[p],
            "migration_paths": MIG,
            "deadline": time.monotonic() + 60,
            "clock": time.monotonic,
            "listings": {},
            "texts": {},
        }

    def test_sibling_naming_it_blocks_demotion(self) -> None:
        listing = ["db/changes/0001_init.py", "db/changes/0002_x.py"]
        texts = {"db/changes/0001_init.py": AL + "op.create_table('payments')\n"}
        base = self._base(listing, texts)
        seen = repo_mentions("db/changes/0002_x.py", DbObject(None, "payments"), **base)  # type: ignore[arg-type]
        assert seen is True

    def test_path_migration_still_reads_only_migrations(self) -> None:
        # db/notes.txt is not a migration by path and is never fetched (a
        # fetch of it would raise KeyError and answer "cannot tell")
        listing = ["db/V1__init.sql", "db/notes.txt", "db/V2__x.sql"]
        texts = {"db/V1__init.sql": "nothing"}
        base = self._base(listing, texts)
        seen = repo_mentions("db/V2__x.sql", DbObject(None, "payments"), **base)  # type: ignore[arg-type]
        assert seen is False

    def test_end_to_end_create_then_drop_stays_high(self) -> None:
        new = (
            AL + "def upgrade():\n    op.create_table('payments')\n    op.drop_table('payments')\n"
        )
        old = AL + "def upgrade():\n    op.create_table('payments')\n"
        res = _run(("db/changes/0002_x.py", new), repo=(("db/changes/0001_init.py", old),))
        assert _high_drops(res), res.findings
