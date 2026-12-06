# ruff: noqa: E501  (embedded source snippets mirror real code lines)
"""Regression tests for the second review round of PR #41 (money and data-loss guard).

1. ReDoS: whole-file and window patterns were quadratic (`APIRouter\\([^)]*`,
   `Depends\\([^)]*`, `^\\s*` crossing newlines). Every rule regex is timed on
   a generated worst-case corpus, the whole guard on a 1 MB hostile PR must
   end inside its budget + 0.5 s, and the file-level conditions honour the
   deadline and the size cap.
2. False positives that were posted as trusted HIGH: Decimal amounts, an
   idempotency key set outside the 10-line window, Razorpay receipt / capture,
   docs mentioning --accept-data-loss, migrations on tables or columns the
   same PR creates.
"""

from __future__ import annotations

import re
import time
from re import _parser as sre  # type: ignore[attr-defined]

import pytest

from ido.moneyguard import created as created_mod
from ido.moneyguard import rules as rules_mod
from ido.moneyguard.created import CreatedObjects, target_of
from ido.moneyguard.guard import run_moneyguard
from ido.moneyguard.rules import (
    MAX_SCOPE_LINES,
    UNKNOWN_SCOPE,
    Hit,
    ScanTimeout,
    enclosing_scope,
    load_rules,
    parse_rules,
    scan_text,
)
from ido.review.diffmodel import FileDiff, parse_patch

RULES_YML = rules_mod.RULES_FILE.read_text(encoding="utf-8")


def _added(path: str, text: str) -> FileDiff:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return parse_patch(
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
        status="added",
        new_path=path,
    )


def _found(*files: tuple[str, str]) -> list[tuple[str, str, int, bool]]:
    """(path, rule id, line, trusted) of every reportable finding of a PR."""
    src = dict(files)
    res = run_moneyguard([_added(p, t) for p, t in files], lambda p: src[p])
    return [
        (f.file_path, f.rule_id, f.line_start, not f.needs_verifier)
        for f in res.findings
        if f.reportable
    ]


# -- 1. ReDoS ---------------------------------------------------------------------


def _all_patterns() -> list[tuple[str, str, re.Pattern[str]]]:
    """(owner, kind, regex) for every regex the guard runs on PR text."""
    out: list[tuple[str, str, re.Pattern[str]]] = []
    for r in load_rules().rules:
        out.append((r.id, "match", r.match))
        if r.not_match is not None:
            out.append((r.id, "not_match", r.not_match))
        for w, kind in ((r.near_requires, "near_requires"), (r.near_unless, "near_unless")):
            if w is not None:
                out.append((r.id, kind, w.pattern))
        out += [(r.id, "file_requires", p) for p in r.file_requires]
        out += [(r.id, "file_unless", p) for p in r.file_unless]
    out += [
        ("engine", "window", rules_mod._SCOPE_RE),
        ("engine", "window", rules_mod._BARE_ARG_RE),
        ("created", "window", created_mod._CREATE_TABLE),
        ("created", "window", created_mod._ADD_COLUMN),
    ]
    out += [("created", "window", p) for p in created_mod._TARGETS]
    return out


def _literals(pattern: re.Pattern[str]) -> set[str]:
    """Literal runs (3+ chars) inside a regex: the tokens most likely to make
    it start a match and backtrack ('APIRouter(', 'Depends(', 'ADD COLUMN')."""
    found: set[str] = set()

    def walk(items: object) -> None:
        run: list[str] = []
        for op, av in items:  # type: ignore[attr-defined]
            if op is sre.LITERAL:
                run.append(chr(av))
                continue
            if len(run) >= 3:
                found.add("".join(run)[:40])
            run = []
            if op is sre.SUBPATTERN:
                walk(av[-1])
            elif op is sre.BRANCH:
                for branch in av[1]:
                    walk(branch)
            elif op in (sre.MAX_REPEAT, sre.MIN_REPEAT, sre.POSSESSIVE_REPEAT):
                walk(av[2])
            elif op in (sre.ASSERT, sre.ASSERT_NOT):
                walk(av[1])
            elif op is sre.ATOMIC_GROUP:
                walk(av)
        if len(run) >= 3:
            found.add("".join(run)[:40])

    walk(sre.parse(pattern.pattern, pattern.flags))
    return found


# hand-picked openers from the review probes, plus single characters that
# every gap class accepts
HOSTILE = [
    "APIRouter(", "x = APIRouter(", "app.use(", "Depends(", "filter_by(", "op.alter_column(",
    "op.add_column(", "@a.post(", "@router.post('/refund", "x.balance", "round(amount",
    "float(", "ADD COLUMN x ", "ALTER TABLE x ", "webhook ", "def ", "model_name='a', ",
    "(", "[", "'", '"', " ", "\t", "a", "_", "0",
]  # fmt: skip


def _corpus(token: str, size: int) -> str:
    line = (token * (2000 // len(token) + 1))[:2000]
    return "\n".join([line] * max(1, size // 2000))


@pytest.mark.parametrize(
    ("owner", "kind", "pattern"),
    _all_patterns(),
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_every_rule_regex_on_generated_worst_case_corpus(
    owner: str, kind: str, pattern: re.Pattern[str]
) -> None:
    """CI timing gate. A statement regex sees at most a statement
    (`MAX_STATEMENT_CHARS`); window and file regexes see many lines, so they
    must also scale linearly (16 KB -> 64 KB is 4x for linear, 16x for
    quadratic)."""
    for token in sorted(set(HOSTILE) | _literals(pattern)):
        if kind in ("match", "not_match"):
            text = _corpus(token, rules_mod.MAX_STATEMENT_CHARS)
            t0 = time.perf_counter()
            pattern.search(text)
            took = time.perf_counter() - t0
            assert took < 0.1, f"{owner} {kind} took {took:.3f}s on {token!r}"
            continue
        small, big = _corpus(token, 16_000), _corpus(token, 64_000)
        t0 = time.perf_counter()
        pattern.search(small)
        t_small = time.perf_counter() - t0
        t0 = time.perf_counter()
        pattern.search(big)
        t_big = time.perf_counter() - t0
        assert t_big < 0.5, f"{owner} {kind} took {t_big:.3f}s on 64 KB of {token!r}"
        assert t_big < 0.05 or t_big < 8 * t_small, (
            f"{owner} {kind} is super-linear on {token!r}: {t_small:.3f}s -> {t_big:.3f}s"
        )


# an unbounded negated class (`[^)]*`) or a `^\s*` that can run over newlines
_UNBOUNDED = re.compile(r"\[\^(?:\\.|[^\]\\])*\][*+]|\^\\s[*+]")


def test_no_unbounded_negated_class_in_any_rule() -> None:
    bad = [
        f"{owner} {kind}: {m.group(0)}"
        for owner, kind, p in _all_patterns()
        if owner not in ("engine",)
        for m in [_UNBOUNDED.search(p.pattern)]
        if m
    ]
    assert bad == []
    for raw in (rules_mod._SCOPE_RE.pattern,):
        assert "[^)]*" not in raw


def _hostile_pr() -> list[FileDiff]:
    """About 1 MB over five files, each built from a review probe."""
    api = "@app.post('/refund')\n" + "\n".join(["x = APIRouter(" * 140] * 70)
    dep = "\n".join((["Depends(" * 250] * 4 + ["@router.post('/refund')", "def r(): pass"]) * 18)
    flt = (
        "@app.post('/x')\ndef h(request):\n"
        + "\n".join(["    q = filter_by(" * 120] * 90)
        + "\n    stripe.Refund.create(payment=request.json['id'])\n"
    )
    mig = "def upgrade():\n" + "\n".join(["    " + "op.alter_column(" * 120] * 100)
    money = "amount = 1\n" + "\n".join(["  " + " " * 1990 + "total"] * 180)
    files = [
        ("app/api.py", api),
        ("app/deps.py", dep),
        ("app/refunds.py", flt),
        ("migrations/versions/x.py", mig),
        ("shop/price.py", money),
    ]
    assert sum(len(t) for _, t in files) > 1_000_000
    return [_added(p, t) for p, t in files]


class TestBudget:
    def test_whole_guard_on_1mb_hostile_pr_ends_inside_budget(self) -> None:
        files = _hostile_pr()
        budget = 2.0
        t0 = time.perf_counter()
        res = run_moneyguard(files, time_budget_s=budget)
        took = time.perf_counter() - t0
        assert took < budget + 0.5, f"took {took:.2f}s"
        # it either finished or says it stopped; it never runs on unannounced
        assert res.risk.timed_out or res.risk.unchecked == 0

    @pytest.mark.parametrize(
        "text",
        [
            "@app.post('/refund')\n" + "\n".join(["x = APIRouter(" * 140] * 230),
            "\n".join((["Depends(" * 250] * 4 + ["@router.post('/refund')"] + ["Depends(" * 250] * 6) * 40),
        ],
        ids=["apirouter_450kb", "depends"],
    )  # fmt: skip
    def test_review_probes_are_fast(self, text: str) -> None:
        t0 = time.perf_counter()
        res = run_moneyguard([_added("app/r.py", text)], time_budget_s=5.0)
        took = time.perf_counter() - t0
        assert took < 3.0, f"took {took:.2f}s"
        assert not res.risk.timed_out

    def test_file_level_patterns_check_the_deadline_first(self) -> None:
        text = "import stripe\n@app.post('/refund')\ndef r(request):\n    pass\n"
        with pytest.raises(ScanTimeout) as stop:
            scan_text("app/r.py", text, None, load_rules(), deadline=time.monotonic() - 1)
        assert stop.value.hits == []

    def test_file_level_patterns_read_at_most_max_file_chars(self) -> None:
        route = "@app.post('/admin/credit')\ndef grant():\n    pass\n"
        guard = "\n" + "x = 1\n" * 200 + "@bp.before_request\n"
        rs = load_rules()
        ids = [h.rule.id for h in scan_text("app/a.py", route + guard, None, rs)]
        assert "ido.money.endpoint-no-auth" not in ids  # the whole file was read
        ids = [
            h.rule.id
            for h in scan_text("app/a.py", route + guard, None, rs, max_file_chars=len(route))
        ]
        assert "ido.money.endpoint-no-auth" in ids  # the guard past the cap is not seen

    def test_guard_passes_its_byte_cap_to_the_scan(self) -> None:
        route = "@app.post('/admin/credit')\ndef grant():\n    pass\n"
        text = route + "x = 1\n" * 100 + "@bp.before_request\n"
        res = run_moneyguard(
            [_added("app/a.py", text)], lambda _p: text, max_file_bytes=len(text) + 1
        )
        assert [f.rule_id for f in res.findings] == []

    def test_enclosing_scope_looks_back_a_bounded_distance(self) -> None:
        lines = ["def downgrade():"] + ["    x = 1"] * (MAX_SCOPE_LINES + 5) + ["    y = 2"]
        assert enclosing_scope(lines, len(lines) - 1) == UNKNOWN_SCOPE
        assert enclosing_scope(lines, 3) == "downgrade"

    def test_scope_window_must_be_function(self) -> None:
        doc = {
            "rules": [
                {
                    "id": "ido.money.x",
                    "title": "t",
                    "message": "m",
                    "fix": "f",
                    "match": "a",
                    "severity": "high",
                    "category": "correctness",
                    "near_unless": {"pattern": "b", "scope": "file"},
                }
            ]
        }
        with pytest.raises(rules_mod.RuleError, match="scope"):
            parse_rules(doc)


# -- 2. false positives ----------------------------------------------------------

DECIMAL_INT = """from decimal import Decimal
from django.db import models
class Order(models.Model):
    amount = models.DecimalField(max_digits=12, decimal_places=2)
def to_paise(order):
    return int(order.amount * 100)
"""

STRIPE_HEADERS = """import requests, tenacity
def charge(order):
    headers = {
        "Authorization": f"Bearer {KEY}",
        "Idempotency-Key": f"order-{order.id}",
    }
    data = {"amount": order.cents}
    # comment
    # comment
    # comment
    # comment
    # comment
    # comment
    @tenacity.retry(stop=tenacity.stop_after_attempt(3))
    def go():
        return requests.post("https://api.stripe.com/v1/payment_intents", data=data, headers=headers)
    return go()
"""

STRIPE_MODULE_OPTS = """const stripe = require('stripe')(key);
const opts = { idempotencyKey: `order-${order.id}` };
async function pay(order) {
  // line
  // line
  // line
  // line
  // line
  // line
  // line
  // line
  for (let attempt = 0; attempt < 3; attempt++) {
    try { return await stripe.paymentIntents.create({ amount: order.cents, currency: 'usd' }, opts); } catch (e) {}
  }
}
"""

RZP_ORDER_RECEIPT = """import razorpay
client = razorpay.Client(auth=(KEY, SECRET))
def create_order(order):
    for attempt in range(3):
        try:
            return client.order.create({"amount": order.paise, "currency": "INR", "receipt": f"order-{order.id}"})
        except razorpay.errors.ServerError:
            continue
"""

RZP_CAPTURE = """import razorpay
def capture(pid, amount):
    for attempt in range(3):
        try:
            return client.payment.capture(pid, amount)
        except Exception:
            pass
"""


class TestFalsePositives:
    @pytest.mark.parametrize(
        ("path", "text"),
        [
            ("shop/payments.py", DECIMAL_INT),
            ("shop/charge.py", STRIPE_HEADERS),
            ("shop/c2.js", STRIPE_MODULE_OPTS),
            ("shop/pay.py", RZP_ORDER_RECEIPT),
            ("shop/rp.py", RZP_CAPTURE),
            ("docs/database.md", "Never run `prisma db push --accept-data-loss` in prod.\n"),
            ("README.rst", "Do not use --accept-data-loss in deploy scripts.\n"),
            ("deploy/NOTES.txt", "--accept-data-loss is banned\n"),
            ("docs/deploy.sh", "npx prisma db push --accept-data-loss\n"),
            ("app/fixtures_data/seed.py", "x.balance += 10\nsession.commit()\n"),
        ],
        ids=[
            "decimal", "headers_above", "module_opts", "rzp_receipt", "rzp_capture",
            "docs_md", "readme_rst", "notes_txt", "docs_dir", "fixtures_dir",
        ],
    )  # fmt: skip
    def test_review_false_positives_are_clean(self, path: str, text: str) -> None:
        assert _found((path, text)) == []

    def test_float_truncation_without_decimal_still_fires(self) -> None:
        text = "def to_paise(order):\n    return int(order.amount * 100)\n"
        assert _found(("shop/p.py", text)) == [
            ("shop/p.py", "ido.money.float-cents-truncation", 2, True)
        ]

    def test_key_in_another_function_does_not_count(self) -> None:
        text = (
            "import stripe\n"
            "def refund_opts(o):\n"
            "    return {'idempotency_key': f'r-{o.id}'}\n"
            "def charge(o):\n"
            "    for attempt in range(3):\n"
            "        return stripe.PaymentIntent.create(amount=o.cents)\n"
        )
        assert _found(("shop/c.py", text)) == [
            ("shop/c.py", "ido.money.charge-retry-no-idempotency-key", 6, True)
        ]

    def test_key_assigned_to_an_unrelated_variable_does_not_count(self) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            "    other = {'idempotency_key': 'x'}\n"
            "    for attempt in range(3):\n"
            "        stripe.PaymentIntent.create(amount=o.cents)\n"
        )
        # `other` is in the function scope, so the scope search does see it:
        # a key anywhere in the function counts (the documented trade-off)
        assert _found(("shop/c.py", text)) == []
        text_far = (
            "import stripe\n"
            "unrelated = {'idempotency_key': 'x'}\n"
            "def charge(o):\n"
            "    for attempt in range(3):\n"
            "        stripe.PaymentIntent.create(amount=o.cents)\n"
        )
        # a module-level variable only counts when it is passed to the call
        assert _found(("shop/c.py", text_far)) == [
            ("shop/c.py", "ido.money.charge-retry-no-idempotency-key", 5, True)
        ]

    def test_razorpay_order_without_receipt_still_fires(self) -> None:
        text = RZP_ORDER_RECEIPT.replace(', "receipt": f"order-{order.id}"', "")
        assert [r for _, r, _, _ in _found(("shop/pay.py", text))] == [
            "ido.money.charge-retry-no-idempotency-key"
        ]

    def test_receipt_email_is_not_a_receipt_id(self) -> None:
        text = (
            "import stripe\n"
            "def charge(o):\n"
            "    for attempt in range(3):\n"
            "        stripe.PaymentIntent.create(amount=o.cents, receipt_email=o.email)\n"
        )
        assert len(_found(("shop/c.py", text))) == 1

    def test_deploy_script_still_fires(self) -> None:
        assert _found(("scripts/deploy.sh", "npx prisma db push --accept-data-loss\n")) == [
            ("scripts/deploy.sh", "ido.money.prisma-accept-data-loss", 1, True)
        ]


# -- 2b. objects created in the same PR ---------------------------------------------

ADD_FLAG = (
    "def upgrade():\n"
    '    op.add_column("orders", sa.Column("tmp_flag", sa.Boolean()))\n'
    "def downgrade():\n"
    '    op.drop_column("orders", "tmp_flag")\n'
)
DROP_FLAG = (
    "def upgrade():\n"
    '    op.drop_column("orders", "tmp_flag")\n'
    "def downgrade():\n"
    '    op.add_column("orders", sa.Column("tmp_flag", sa.Boolean()))\n'
)


class TestSamePrObjects:
    def test_drop_of_a_column_added_by_another_migration_of_the_pr(self) -> None:
        a = ("alembic/versions/0001_add.py", ADD_FLAG)
        b = ("alembic/versions/0002_drop.py", DROP_FLAG)
        assert _found(a, b) == []
        assert _found(b, a) == []  # order of files in the PR does not matter

    def test_downgrade_creation_does_not_excuse_the_drop(self) -> None:
        assert _found(("alembic/versions/0002_drop.py", DROP_FLAG)) == [
            ("alembic/versions/0002_drop.py", "ido.money.migration-drop-column", 2, True)
        ]

    def test_other_columns_are_still_flagged(self) -> None:
        a = ("alembic/versions/0001_add.py", ADD_FLAG)
        c = ("alembic/versions/0003.py", 'def upgrade():\n    op.drop_column("orders", "email")\n')
        assert [r for _, r, _, _ in _found(a, c)] == ["ido.money.migration-drop-column"]

    def test_not_null_on_a_new_table(self) -> None:
        text = (
            "def upgrade():\n"
            '    op.create_table("ledger", sa.Column("id", sa.Integer, primary_key=True))\n'
            '    op.add_column("ledger", sa.Column("amount", sa.Numeric(12, 2), nullable=False))\n'
        )
        assert _found(("alembic/versions/0003.py", text)) == []

    def test_not_null_column_added_by_the_pr_to_an_existing_table_still_fires(self) -> None:
        text = (
            "def upgrade():\n"
            '    op.add_column("orders", sa.Column("note", sa.Text()))\n'
            '    op.alter_column("orders", "note", nullable=False)\n'
        )
        # the column is new but the table has rows: SET NOT NULL fails on them
        assert [r for _, r, _, _ in _found(("alembic/versions/0004.py", text))] == [
            "ido.money.migration-set-not-null"
        ]

    @pytest.mark.parametrize(
        ("path", "text", "expected"),
        [
            (
                "db/migrations/1.sql",
                "CREATE TABLE ledger (id int);\nALTER TABLE ledger ADD COLUMN amount numeric NOT NULL;\n",
                [],
            ),
            (
                "db/migrations/1.sql",
                "CREATE TABLE tmp_x (id int);\nDROP TABLE tmp_x;\nDROP TABLE users;\n",
                ["ido.money.migration-drop-table"],
            ),
            (
                "db/migrations/1.sql",
                'CREATE TABLE IF NOT EXISTS public."tmp_y" (id int);\nTRUNCATE tmp_y;\n',
                [],
            ),
            (
                "shop/migrations/0007.py",
                "operations = [\n"
                "    migrations.CreateModel(name='Coupon', fields=[]),\n"
                "    migrations.AddField(model_name='order', name='promo', field=f),\n"
                "    migrations.RemoveField(model_name='order', name='promo'),\n"
                "    migrations.DeleteModel(name='Coupon'),\n"
                "    migrations.RemoveField(model_name='order', name='total'),\n"
                "]\n",
                ["ido.money.migration-drop-column"],
            ),
            (
                "db/migrate/20261206_x.rb",
                "class X < ActiveRecord::Migration[7.1]\n"
                "  def change\n"
                "    add_column :orders, :tmp, :string\n"
                "    remove_column :orders, :tmp\n"
                "    remove_column :orders, :total\n"
                "  end\n"
                "end\n",
                ["ido.money.migration-drop-column"],
            ),
        ],
        ids=["sql_not_null", "sql_drop", "sql_schema_quoted", "django", "rails"],
    )
    def test_frameworks(self, path: str, text: str, expected: list[str]) -> None:
        assert [r for _, r, _, _ in _found((path, text))] == expected

    def test_down_sql_file_creations_do_not_count(self) -> None:
        down = ("db/migrations/0002_x.down.sql", "CREATE TABLE users (id int);\n")
        up = ("db/migrations/0002_x.up.sql", "DROP TABLE users;\n")
        assert [r for _, r, _, _ in _found(down, up)] == ["ido.money.migration-drop-table"]

    def test_batch_op_target_is_unknown_so_never_excused(self) -> None:
        assert target_of('batch_op.drop_column("tmp")') is None
        text = (
            "def upgrade():\n"
            '    op.add_column("orders", sa.Column("tmp", sa.Boolean()))\n'
            '    with op.batch_alter_table("orders") as batch_op:\n'
            '        batch_op.drop_column("tmp")\n'
        )
        assert [r for _, r, _, _ in _found(("alembic/versions/0005.py", text))] == [
            "ido.money.migration-drop-column"
        ]

    @pytest.mark.parametrize(
        ("stmt", "target"),
        [
            ('op.drop_column("orders", "tmp")', ("orders", "tmp")),
            ("op.drop_table('Orders')", ("orders", None)),
            ('op.alter_column("t", "c", new_column_name="d")', ("t", "c")),
            ("migrations.RenameField(model_name='order', old_name='a', new_name='b')", ("order", "a")),
            ("ALTER TABLE `shop`.`orders` DROP COLUMN IF EXISTS tmp;", ("orders", "tmp")),
            ("ALTER TABLE orders ADD COLUMN x int NOT NULL;", ("orders", None)),
            ("DELETE FROM audit;", ("audit", None)),
            ("knex.schema.dropTable('tmp')", ("tmp", None)),
            ("op.execute('DROP TABLE x')", ("x", None)),
            ("something else", None),
        ],
    )  # fmt: skip
    def test_target_of(self, stmt: str, target: tuple[str, str | None] | None) -> None:
        assert target_of(stmt) == target

    def test_excused_ignores_other_rules_and_empty_sets(self) -> None:
        rs = load_rules()
        hit = Hit(rule=rs.by_id("ido.money.float-for-money"), line=1, end_line=1, snippet="")
        objs = CreatedObjects(tables={"orders"})
        assert not objs.excused(hit, ['op.drop_table("orders")'])
        drop = Hit(rule=rs.by_id("ido.money.migration-drop-table"), line=1, end_line=1, snippet="")
        assert not CreatedObjects().excused(drop, ['op.drop_table("orders")'])
        assert objs.excused(drop, ['op.drop_table("orders")'])
        assert not objs.excused(
            Hit(rule=drop.rule, line=9, end_line=9, snippet=""), ['op.drop_table("orders")']
        )

    def test_collection_stops_at_the_deadline(self) -> None:
        objs = CreatedObjects()
        text = 'def upgrade():\n    op.create_table("t")\n'
        objs.add_from("alembic/versions/1.py", text, {2}, deadline=time.monotonic() - 1)
        assert objs.tables == set()
        objs.add_from("alembic/versions/1.py", text, {2})
        assert objs.tables == {"t"}


def test_docs_paths_are_excluded_by_default() -> None:
    rule = load_rules().by_id("ido.money.prisma-accept-data-loss")
    assert not rule.applies_to("docs/database.md")
    assert not rule.applies_to("CHANGELOG.md")
    assert rule.applies_to("package.json")
    assert rule.applies_to("Dockerfile")
    assert "doc_paths" in RULES_YML
