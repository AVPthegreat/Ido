# ruff: noqa: E501  (embedded source snippets mirror real code lines)
"""Regression tests for the third review round of PR #41 (money and data-loss guard).

Ted's rule: an exception may DEMOTE a finding (MEDIUM, through the verifier),
never SUPPRESS it.

1. Same-migration creations hid real drops: drop and re-add, IF NOT EXISTS,
   schema mismatch, a string holding op.create_table. Now only a creation
   earlier in the same function, in code, exact schema, and no other
   migration in the repo naming the object, demotes the hit.
2. A big early file used up the budget and the risk still said "low":
   migrations and money files are scanned first, and any unchecked file makes
   the level "incomplete".
3. Any `receipt =` or a log string naming idempotency_key excused a retry.
4. Decimal anywhere in the file hid int(price * 100).
5. docs/ skip only by prose extension.
6. The unbounded-class lint missed `{0,}` / `{1,}`.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

import pytest

from ido.db.models import FindingSeverity
from ido.moneyguard import codeview
from ido.moneyguard import guard as guard_mod
from ido.moneyguard.created import DbObject, creations_in, mentions
from ido.moneyguard.guard import MoneyRisk, repo_mentions, run_moneyguard
from ido.moneyguard.rules import RuleError, load_rules, parse_rules
from ido.review.diffmodel import FileDiff, parse_patch

MIG = load_rules().migration_paths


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


def _found(*files: tuple[str, str], **kw: object) -> list[tuple[str, int, bool]]:
    """(rule id, line, trusted) of every reportable finding."""
    res = _run(*files, **kw)  # type: ignore[arg-type]
    return [(f.rule_id, f.line_start, not f.needs_verifier) for f in res.findings if f.reportable]


DROP_COL = ("ido.money.migration-drop-column",)
DROP_TABLE = "ido.money.migration-drop-table"


# -- 1. same-migration creations ------------------------------------------------------


class TestSameMigrationDemotion:
    def test_create_then_drop_is_demoted_not_hidden(self) -> None:
        text = 'def upgrade():\n    op.create_table("scratch", sa.Column("id", sa.Integer))\n    op.drop_table("scratch")\n'
        res = _run(("alembic/versions/0001.py", text))
        [f] = [f for f in res.findings if f.reportable]
        assert (f.rule_id, f.line_start) == (DROP_TABLE, 3)
        assert f.needs_verifier and f.confidence == "MEDIUM"
        assert f.severity == FindingSeverity.medium
        assert "Demoted to the verifier" in f.message
        assert res.risk.demoted == 1
        assert res.risk.level == "low" and res.risk.candidates == 1

    @pytest.mark.parametrize(
        ("path", "text", "line"),
        [
            (
                "alembic/versions/0010.py",
                'def upgrade():\n    op.drop_column("orders", "email")\n    op.add_column("orders", sa.Column("email", sa.String()))\n',
                2,
            ),
            (
                "db/migrations/0014.sql",
                "DROP TABLE payments;\nCREATE TABLE payments (id int);\n",
                1,
            ),
            (
                "shop/migrations/0012.py",
                "operations = [\n    migrations.RemoveField(model_name='order', name='total'),\n    migrations.AddField(model_name='order', name='total', field=f),\n]\n",
                2,
            ),
            (
                "db/migrate/20261206_x.rb",
                "class X < ActiveRecord::Migration[7.1]\n  def change\n    remove_column :orders, :total\n    add_column :orders, :total, :decimal\n  end\nend\n",
                3,
            ),
        ],
        ids=["alembic", "sql", "django", "rails"],
    )
    def test_drop_then_readd_stays_high(self, path: str, text: str, line: int) -> None:
        [(rule, n, trusted)] = _found((path, text))
        assert rule in (DROP_TABLE, *DROP_COL) and n == line and trusted

    @pytest.mark.parametrize(
        ("path", "text", "line"),
        [
            (
                "db/migrations/1.sql",
                "CREATE TABLE IF NOT EXISTS payments (id int);\nDROP TABLE payments;\n",
                2,
            ),
            (
                "db/migrations/1.sql",
                "create table if not exists payments (id int);\ntruncate payments;\n",
                2,
            ),
            (
                "alembic/versions/1.py",
                'def upgrade():\n    op.create_table("payments", sa.Column("id", sa.Integer), if_not_exists=True)\n    op.drop_table("payments")\n',
                3,
            ),
            (
                "db/migrations/1.js",
                "exports.up = async function (knex) {\n  await knex.schema.createTableIfNotExists('payments', t => {});\n  await knex.schema.dropTable('payments');\n};\n",
                3,
            ),
            (
                "db/migrations/1.sql",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS total numeric;\nALTER TABLE orders DROP COLUMN total;\n",
                2,
            ),
            (
                "db/migrate/1_x.rb",
                "class X < ActiveRecord::Migration[7.1]\n  def change\n    create_table :payments, if_not_exists: true\n    drop_table :payments\n  end\nend\n",
                4,
            ),
        ],
        ids=["sql", "sql_lower_truncate", "alembic_kw", "knex", "add_column", "rails"],
    )
    def test_if_not_exists_never_counts(self, path: str, text: str, line: int) -> None:
        found = _found((path, text))
        assert (line, True) in [(n, t) for _, n, t in found], found

    @pytest.mark.parametrize(
        "text",
        [
            "CREATE TABLE staging.payments (id int);\nDROP TABLE public.payments;\n",
            "CREATE TABLE staging.payments (id int);\nDROP TABLE payments;\n",
            "CREATE TABLE payments (id int);\nDROP TABLE public.payments;\n",
            'CREATE TABLE "staging"."payments" (id int);\nDROP TABLE "public"."payments";\n',
        ],
        ids=["both_qualified", "qualified_vs_bare", "bare_vs_qualified", "quoted"],
    )
    def test_schema_must_match_exactly(self, text: str) -> None:
        assert _found(("db/migrations/1.sql", text)) == [(DROP_TABLE, 2, True)]

    def test_alembic_schema_kwarg(self) -> None:
        text = (
            "def upgrade():\n"
            '    op.create_table("payments", sa.Column("id", sa.Integer), schema="staging")\n'
            '    op.drop_table("payments")\n'
            '    op.create_table("tmp", sa.Column("id", sa.Integer), schema="staging")\n'
            '    op.drop_table("tmp", schema="staging")\n'
        )
        assert _found(("alembic/versions/1.py", text)) == [
            (DROP_TABLE, 3, True),
            (DROP_TABLE, 5, False),
        ]

    @pytest.mark.parametrize(
        ("path", "text", "line"),
        [
            (
                "alembic/versions/0011.py",
                'def upgrade():\n    note = "op.create_table(\'payments\') ran in 0003"\n    op.drop_table("payments")\n',
                3,
            ),
            (
                "alembic/versions/0011.py",
                "def upgrade():\n    x = 1  # op.create_table('payments')\n    op.drop_table(\"payments\")\n",
                3,
            ),
            (
                "alembic/versions/0011.py",
                'def upgrade():\n    """op.create_table("payments") was in 0003"""\n    op.drop_table("payments")\n',
                3,
            ),
            (
                "db/migrations/1.sql",
                "SELECT 1; -- CREATE TABLE payments (id int);\nINSERT INTO log VALUES ('CREATE TABLE payments');\nDROP TABLE payments;\n",
                3,
            ),
        ],
        ids=["string", "comment", "docstring", "sql_comment_and_value"],
    )
    def test_creation_in_a_string_or_comment_does_not_count(
        self, path: str, text: str, line: int
    ) -> None:
        assert _found((path, text)) == [(DROP_TABLE, line, True)]

    def test_sql_inside_op_execute_is_not_a_creation(self) -> None:
        text = (
            "def upgrade():\n"
            '    op.execute("CREATE TABLE payments (id int)")\n'
            '    op.drop_table("payments")\n'
        )
        assert _found(("alembic/versions/1.py", text)) == [(DROP_TABLE, 3, True)]

    def test_creation_in_another_function_does_not_count(self) -> None:
        text = (
            "def helper():\n"
            '    op.create_table("payments", sa.Column("id", sa.Integer))\n'
            "def upgrade():\n"
            '    op.drop_table("payments")\n'
        )
        assert _found(("alembic/versions/1.py", text)) == [(DROP_TABLE, 4, True)]

    def test_multi_object_drop_is_never_demoted(self) -> None:
        text = "CREATE TABLE tmp (id int);\nDROP TABLE tmp, payments;\n"
        assert _found(("db/migrations/1.sql", text)) == [(DROP_TABLE, 2, True)]

    def test_creation_on_an_unchanged_line_does_not_count(self) -> None:
        text = 'def upgrade():\n    op.create_table("t", sa.Column("id", sa.Integer))\n    op.drop_table("t")\n'
        lines = text.splitlines()
        patch = (
            "--- a/alembic/versions/1.py\n+++ b/alembic/versions/1.py\n@@ -1,2 +1,3 @@\n"
            f" {lines[0]}\n {lines[1]}\n+{lines[2]}\n"
        )
        fd = parse_patch(patch, status="modified", new_path="alembic/versions/1.py")
        res = run_moneyguard([fd], lambda _p: text, list_dir=lambda _d: ["alembic/versions/1.py"])
        assert [(f.rule_id, f.authoritative) for f in res.findings if f.reportable] == [
            (DROP_TABLE, True)
        ]


class TestRepoCheck:
    TEXT = 'def upgrade():\n    op.create_table("payments", sa.Column("id", sa.Integer))\n    op.drop_table("payments")\n'

    def test_another_migration_naming_the_table_keeps_it_high(self) -> None:
        old = (
            "alembic/versions/0003_payments.py",
            'def upgrade():\n    op.create_table("payments")\n',
        )
        assert _found(("alembic/versions/0009.py", self.TEXT), repo=(old,)) == [
            (DROP_TABLE, 3, True)
        ]

    def test_unrelated_migrations_allow_the_demotion(self) -> None:
        old = ("alembic/versions/0003_users.py", 'def upgrade():\n    op.create_table("users")\n')
        assert _found(("alembic/versions/0009.py", self.TEXT), repo=(old,)) == [
            (DROP_TABLE, 3, False)
        ]

    def test_column_needs_table_and_column_named(self) -> None:
        text = 'def upgrade():\n    op.add_column("orders", sa.Column("tmp", sa.Boolean()))\n    op.drop_column("orders", "tmp")\n'
        orders = ("alembic/versions/0001.py", 'op.create_table("orders", sa.Column("total"))\n')
        assert _found(("alembic/versions/0009.py", text), repo=(orders,)) == [
            (DROP_COL[0], 3, False)
        ]
        with_tmp = ("alembic/versions/0002.py", 'op.add_column("orders", sa.Column("tmp"))\n')
        assert _found(("alembic/versions/0009.py", text), repo=(orders, with_tmp)) == [
            (DROP_COL[0], 3, True)
        ]

    def test_no_listing_means_no_demotion(self) -> None:
        assert _found(("alembic/versions/0009.py", self.TEXT), listing=False) == [
            (DROP_TABLE, 3, True)
        ]

    def _check(self, **kw: object) -> bool | None:
        base: dict[str, object] = {
            "list_dir": lambda _d: ["migrations/0001.py", "migrations/0002.py"],
            "fetch": lambda _p: "nothing here",
            "migration_paths": MIG,
            "deadline": time.monotonic() + 60,
            "clock": time.monotonic,
            "listings": {},
            "texts": {},
        }
        base.update(kw)
        return repo_mentions("migrations/0002.py", DbObject(None, "payments"), **base)  # type: ignore[arg-type]

    def test_repo_mentions_unknown_cases(self) -> None:
        def boom(_x: str) -> list[str]:
            raise RuntimeError("404")

        def boom_text(_x: str) -> str:
            raise RuntimeError("404")

        assert self._check() is False
        assert self._check(list_dir=None) is None
        assert self._check(fetch=None) is None
        assert self._check(list_dir=boom) is None
        assert self._check(fetch=boom_text) is None
        assert self._check(deadline=time.monotonic() - 1) is None
        many = [f"migrations/{i:04d}.py" for i in range(guard_mod.MAX_REPO_MIGRATIONS + 2)]
        assert self._check(list_dir=lambda _d: many) is None
        assert self._check(fetch=lambda _p: "op.drop_table('PAYMENTS')") is True
        # non-migration files in the folder are not read
        assert self._check(list_dir=lambda _d: ["m/README.md"], fetch=boom_text) is False
        assert self._check(list_dir=lambda _d: ["migrations/0002.py"]) is False  # only itself

    def test_listing_and_texts_are_cached(self) -> None:
        calls: list[str] = []

        def lst(d: str) -> list[str]:
            calls.append(d)
            return ["migrations/0001.py"]

        listings: dict[str, list[str] | None] = {}
        texts: dict[str, str | None] = {}
        for _ in range(3):
            self._check(list_dir=lst, listings=listings, texts=texts)
        assert calls == ["migrations"] and list(texts) == ["migrations/0001.py"]

    def test_mentions_and_creations_helpers(self) -> None:
        assert mentions("op.create_table('Payments')", DbObject(None, "payments"))
        assert not mentions("payments_archive", DbObject(None, "payments"))
        assert not mentions("orders only", DbObject(None, "orders", "tmp"))
        stmt = 'op.create_table("t")'
        assert [o for o, _ in creations_in(stmt, codeview.strip(stmt, "x.py"))] == [
            DbObject(None, "t")
        ]
        sql = "ALTER TABLE t ADD CONSTRAINT c UNIQUE (x)"
        assert creations_in(sql, codeview.strip(sql, "x.sql")) == []


# -- 2. order and incomplete risk -----------------------------------------------------


class TestOrderAndIncomplete:
    def test_migrations_then_money_files_first(self) -> None:
        order: list[str] = []
        files = {
            "app/util.py": "def f():\n    return 1\n",
            "shop/payments.py": "def pay(amount):\n    return amount\n",
            "alembic/versions/1.py": 'def upgrade():\n    op.add_column("t", sa.Column("c", sa.Text()))\n',
        }

        def fetch(p: str) -> str:
            order.append(p)
            return files[p]

        run_moneyguard([_added(p, t) for p, t in files.items()], fetch)
        assert order == ["alembic/versions/1.py", "shop/payments.py", "app/util.py"]

    def test_big_early_file_cannot_starve_the_migration(self) -> None:
        big = "def f():\n    return 1\n"
        mig = 'def upgrade():\n    op.drop_column("orders", "email")\n'

        def fetch(p: str) -> str:
            if p == "app/big.py":
                time.sleep(0.4)
                return big
            return mig

        res = run_moneyguard(
            [_added("app/big.py", big), _added("alembic/versions/1.py", mig)],
            fetch,
            time_budget_s=0.2,
        )
        assert [f.rule_id for f in res.findings if f.reportable] == [DROP_COL[0]]
        assert res.risk.level == "high"
        assert res.risk.timed_out and res.risk.unchecked == 1
        assert "1 file(s) not checked" in res.risk.line()

    def test_unchecked_file_makes_the_risk_incomplete(self) -> None:
        mig = 'def upgrade():\n    op.add_column("t", sa.Column("c", sa.Text()))\n'
        late = "def pay(amount):\n    return amount\n"

        def fetch(p: str) -> str:
            if p == "alembic/versions/1.py":
                time.sleep(0.3)
                return mig
            return late

        res = run_moneyguard(
            [_added("shop/payments.py", late), _added("alembic/versions/1.py", mig)],
            fetch,
            time_budget_s=0.1,
        )
        assert res.risk.level == "incomplete"
        line = res.risk.line()
        # the migration's scan hit the deadline, so it counts as not checked too
        assert line.startswith("**Money/data risk: INCOMPLETE (2 file(s) not checked)**")
        assert "LOW" not in line and "NONE" not in line
        assert res.relevant  # the model pass still runs

    def test_too_big_file_makes_the_risk_incomplete(self) -> None:
        text = "def f():\n    return 1\n"
        res = run_moneyguard([_added("app/f.py", text)], lambda _p: text, max_file_bytes=5)
        assert res.risk.level == "incomplete" and res.risk.not_checked == 1
        assert "INCOMPLETE (1 file(s) not checked)" in res.risk.line()

    def test_nothing_unchecked_keeps_none(self) -> None:
        text = "def f():\n    return 1\n"
        res = run_moneyguard([_added("app/f.py", text)], lambda _p: text)
        assert res.risk.level == "none"

    def test_risk_object(self) -> None:
        r = MoneyRisk(level="incomplete", unchecked=2, too_big=1, demoted=3)
        assert r.escalate_with_model(0, 1).level == "incomplete"
        assert r.escalate_with_model(1, 0).level == "high"
        assert r.to_dict()["demoted"] == 3 and r.to_dict()["level"] == "incomplete"
        assert "INCOMPLETE (3 file(s) not checked)" in r.line()
        assert "no rule fired on the files that were checked" in r.line()


# -- 3. receipt and key search --------------------------------------------------------

RETRY = "ido.money.charge-retry-no-idempotency-key"


class TestRetryKeys:
    def test_receipt_on_stripe_is_not_an_excuse(self) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            '    receipt = f"order-{o.id}"\n'
            "    for attempt in range(3):\n"
            '        stripe.PaymentIntent.create(amount=o.cents, metadata={"receipt": receipt})\n'
        )
        assert _found(("shop/c.py", text)) == [(RETRY, 5, True)]

    def test_receipt_on_a_razorpay_order_is_demoted(self) -> None:
        text = (
            "import razorpay\n"
            "def create_order(o):\n"
            "    for attempt in range(3):\n"
            '        client.order.create({"amount": o.paise, "currency": "INR", "receipt": f"o-{o.id}"})\n'
        )
        res = _run(("shop/pay.py", text))
        [f] = [f for f in res.findings if f.reportable]
        assert (f.rule_id, f.line_start, f.needs_verifier) == (RETRY, 4, True)
        assert f.severity == FindingSeverity.medium and "receipt" in f.message

    def test_receipt_in_a_dict_passed_to_the_razorpay_call(self) -> None:
        text = (
            "import razorpay\n"
            "def create_order(o):\n"
            '    data = {"amount": o.paise, "receipt": f"o-{o.id}"}\n'
            "    for attempt in range(3):\n"
            "        client.order.create(data)\n"
        )
        assert _found(("shop/pay.py", text)) == [(RETRY, 5, False)]

    def test_receipt_elsewhere_in_the_function_does_not_count(self) -> None:
        text = (
            "import razorpay\n"
            "def create_order(o):\n"
            "    receipt = send_receipt_email(o)\n"
            "    for attempt in range(3):\n"
            '        client.order.create({"amount": o.paise, "currency": "INR"})\n'
        )
        assert _found(("shop/pay.py", text)) == [(RETRY, 5, True)]

    def test_razorpay_word_only_in_a_comment_does_not_count(self) -> None:
        text = (
            "# like razorpay\n"
            "import payments\n"
            "def create_order(o):\n"
            "    for attempt in range(3):\n"
            '        client.orders.create({"amount": o.paise, "receipt": "r"})\n'
        )
        assert _found(("shop/pay.py", text)) == [(RETRY, 5, True)]

    @pytest.mark.parametrize(
        "line",
        [
            '        log.warning("retrying without an idempotency_key")',
            "        x = 1  # TODO add idempotency_key",
            '        log.info(f"Idempotency-Key missing for {o.id}")',
        ],
        ids=["log_string", "comment", "fstring"],
    )
    def test_strings_and_comments_naming_a_key_do_not_count(self, line: str) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            "    for attempt in range(3):\n"
            f"{line}\n"
            "        stripe.PaymentIntent.create(amount=o.cents)\n"
        )
        assert _found(("shop/c.py", text)) == [(RETRY, 5, True)]

    def test_docstring_naming_a_key_does_not_count(self) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            '    """Should send an idempotency_key one day."""\n'
            "    for attempt in range(3):\n"
            "        stripe.PaymentIntent.create(amount=o.cents)\n"
        )
        assert _found(("shop/c.py", text)) == [(RETRY, 5, True)]

    @pytest.mark.parametrize(
        "key",
        [
            '        headers = {"Idempotency-Key": f"o-{o.id}"}',
            "        opts = dict(idempotency_key=f'o-{o.id}')",
            '        headers["PayPal-Request-Id"] = str(o.id)',
        ],
        ids=["header_literal", "kwarg", "subscript"],
    )
    def test_real_keys_still_count(self, key: str) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            "    for attempt in range(3):\n"
            f"{key}\n"
            "        stripe.PaymentIntent.create(amount=o.cents, headers=headers)\n"
        )
        assert _found(("shop/c.py", text)) == []


# -- 4. Decimal per function ----------------------------------------------------------

TRUNC = "ido.money.float-cents-truncation"


class TestDecimalPerFunction:
    def test_decimal_in_another_function_does_not_hide(self) -> None:
        text = (
            "from decimal import Decimal\n"
            "def tax(subtotal):\n"
            '    return subtotal * Decimal("0.18")\n'
            "def to_paise(price):\n"
            "    return int(price * 100)\n"
        )
        assert _found(("shop/p.py", text)) == [(TRUNC, 5, True)]

    def test_decimal_in_the_same_function_demotes(self) -> None:
        text = (
            "from decimal import Decimal\n"
            "def to_paise(raw):\n"
            "    price = Decimal(raw)\n"
            "    return int(price * 100)\n"
        )
        res = _run(("shop/p.py", text))
        [f] = [f for f in res.findings if f.reportable]
        assert (f.rule_id, f.line_start, f.needs_verifier) == (TRUNC, 4, True)
        assert f.severity == FindingSeverity.medium and "Decimal" in f.message

    def test_decimal_in_a_comment_or_string_does_not_demote(self) -> None:
        text = (
            "def to_paise(price):\n"
            '    log.info("should use Decimal")  # Decimal later\n'
            "    return int(price * 100)\n"
        )
        assert _found(("shop/p.py", text)) == [(TRUNC, 3, True)]

    def test_float_rounding_no_longer_hidden_by_decimal_elsewhere(self) -> None:
        text = (
            "from decimal import Decimal\n"
            "def a(x):\n"
            "    return Decimal(x)\n"
            "def gst(subtotal):\n"
            "    return round(subtotal * 0.18, 2)\n"
        )
        assert _found(("shop/g.py", text)) == [("ido.money.float-rounding", 5, False)]


# -- 5. docs by extension only --------------------------------------------------------


def test_docs_skip_is_by_extension_only() -> None:
    rule = load_rules().by_id("ido.money.prisma-accept-data-loss")
    assert rule.applies_to("docs/tools/reset_db.py")
    assert rule.applies_to("docs/deploy.sh")
    for path in ("docs/a.md", "docs/a.rst", "docs/a.txt", "docs/a.adoc", "README.md"):
        assert not rule.applies_to(path)
    text = (
        'import subprocess\nsubprocess.run(["npx", "prisma", "db", "push", "--accept-data-loss"])\n'
    )
    assert _found(("docs/tools/reset_db.py", text)) == [
        ("ido.money.prisma-accept-data-loss", 2, True)
    ]


# -- 6. unbounded-class lint ----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "bad"),
    [
        (r"[^)]*", True),
        (r"[^)]+", True),
        (r"[^)]{0,}", True),
        (r"[^)]{1,}", True),
        (r"[^\]]{0,}", True),
        (r"^\s{0,}", True),
        (r"^\s{1,}", True),
        (r"[^)]{0,200}", False),
        (r"[^)]{1,200}", False),
        (r"[a-z]{0,}", False),
    ],
)
def test_unbounded_lint_catches_open_ranges(raw: str, bad: bool) -> None:
    from tests.unit.test_moneyguard_round2 import _UNBOUNDED

    assert bool(_UNBOUNDED.search(raw)) is bad


# -- engine pieces ---------------------------------------------------------------------


class TestCodeview:
    def test_same_length_and_lines(self) -> None:
        text = 'a = "x y"  # c\nb = """doc\nmore"""\nc = \'k\'\n'
        out = codeview.strip(text, "f.py")
        assert len(out) == len(text) and out.count("\n") == text.count("\n")
        assert "x y" not in out and "doc" not in out and "more" not in out and "# c" not in out
        assert out.startswith('a = "   "')

    def test_keep_keys(self) -> None:
        text = 'h = {"Idempotency-Key": k, "msg": "no key here"}'
        out = codeview.strip(text, "f.py", keep_keys=True)
        assert '"Idempotency-Key"' in out and "no key here" not in out and '"msg"' in out

    def test_sql_keeps_identifiers(self) -> None:
        text = "CREATE TABLE \"p\" (`x` int); -- note\nINSERT INTO t VALUES ('a''b');\n"
        out = codeview.strip(text, "m.sql")
        assert '"p"' in out and "`x`" in out and "note" not in out and "a''b" not in out

    def test_js_comments_and_templates(self) -> None:
        text = "const a = `idempotencyKey ${x}`; // idempotencyKey\n/* idempotencyKey */ b()\n"
        assert "idempotencyKey" not in codeview.strip(text, "f.ts")

    def test_in_code(self) -> None:
        text = 'x("op.create_table")\nop.create_table("t")'
        out = codeview.strip(text, "f.py")
        assert not codeview.in_code(out, text, text.index("op.create_table"))
        assert codeview.in_code(out, text, text.rindex("op.create_table"))
        assert not codeview.in_code(out, text, len(text) + 3)


class TestRuleParsing:
    def _doc(self, demote: object) -> dict[str, object]:
        return {
            "rules": [
                {
                    "id": "ido.money.x",
                    "title": "t",
                    "message": "m",
                    "fix": "f",
                    "match": "a",
                    "severity": "high",
                    "category": "correctness",
                    "demote_unless": demote,
                }
            ]
        }

    def test_demote_unless_needs_a_reason_and_a_list(self) -> None:
        with pytest.raises(RuleError, match="reason"):
            parse_rules(self._doc([{"pattern": "b"}]))
        with pytest.raises(RuleError, match="list"):
            parse_rules(self._doc({"pattern": "b", "reason": "r"}))

    def test_demote_unless_parses(self) -> None:
        rs = parse_rules(
            self._doc(
                [
                    {
                        "pattern": "b",
                        "reason": "r  x",
                        "scope": "call",
                        "strip_strings": True,
                        "call_requires": "c",
                    }
                ]
            )
        )
        [d] = rs.rules[0].demote_unless
        assert d.reason == "r x" and d.window.call_scope and d.window.strip_strings
        assert d.call_requires is not None and re.fullmatch(d.call_requires, "c")

    def test_demoted_hit_loses_to_a_real_one_in_its_family(self) -> None:
        # same line, same family: a demoted HIGH ranks as medium
        from ido.moneyguard.rules import Hit, _collapse_families

        rs = load_rules()
        high = Hit(rule=rs.by_id("ido.money.migration-drop-column"), line=1, end_line=1, snippet="")
        high.extra["demoted"] = "r"
        other = Hit(rule=rs.by_id("ido.money.migration-drop-table"), line=1, end_line=1, snippet="")
        assert _collapse_families([high, other]) == [other]
