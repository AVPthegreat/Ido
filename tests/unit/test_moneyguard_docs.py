"""Money words in documentation do not make a PR money relevant (demo day fix).

A README section saying "every amount is in paise" graded a harmless docs PR
"Money/data risk: LOW". Prose files (Markdown, reST, AsciiDoc) are now never
money relevant on their own; code with the same words still is, and a
migration stays a migration whatever its extension.
"""

from __future__ import annotations

import pytest

from ido.moneyguard.guard import is_money_relevant, run_moneyguard
from ido.moneyguard.rules import load_rules
from ido.review.diffmodel import FileDiff, parse_patch

RULES = load_rules()
PROSE = "## Prices\n\nEvery amount in `shop/` is in paise. Refunds go through Razorpay.\n"


def _added(path: str, text: str) -> FileDiff:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return parse_patch(
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
        status="added",
        new_path=path,
    )


@pytest.mark.parametrize(
    "path", ["README.md", "docs/payments.md", "docs/billing.rst", "CHANGES.markdown", "a.adoc"]
)
def test_docs_with_money_words_are_not_relevant(path: str) -> None:
    f = _added(path, PROSE)
    assert not is_money_relevant(f, RULES)
    risk = run_moneyguard([f], lambda p: PROSE).risk
    assert risk.level == "none"
    assert "no payment, money or migration code changed" in risk.line()


def test_code_with_the_same_words_is_still_relevant() -> None:
    code = "def to_rupees(paise: int) -> str:\n    return f'Rs {paise / 100:.2f}'\n"
    f = _added("shop/fmt.py", code)
    assert is_money_relevant(f, RULES)
    assert run_moneyguard([f], lambda p: code).risk.level == "low"


def test_requirements_txt_adding_a_payment_sdk_is_still_relevant() -> None:
    f = _added("requirements.txt", "stripe==11.0.0\n")
    assert is_money_relevant(f, RULES)


def test_docs_plus_money_code_is_still_low() -> None:
    code = "def refund(amount):\n    return amount\n"
    files = [_added("README.md", PROSE), _added("shop/refund.py", code)]
    src = {"README.md": PROSE, "shop/refund.py": code}
    risk = run_moneyguard(files, lambda p: src[p]).risk
    assert risk.level == "low"
    assert risk.relevant_files == ["shop/refund.py"]


def test_sql_migration_still_scanned_and_relevant() -> None:
    mig = "ALTER TABLE orders DROP COLUMN amount;\n"
    f = _added("db/migrations/V2__drop.sql", mig)
    assert is_money_relevant(f, RULES)
    assert run_moneyguard([f], lambda p: mig).risk.level == "high"
