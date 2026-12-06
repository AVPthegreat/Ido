"""Regression tests for fix 10 of PR #39 (re-check of 31cc87b, 6 Dec 2026).

1. MEDIUM: the crash-site binding checked type, file, function and line,
   not the cause. A test could feed a made-up input (an int where a dict is
   expected) so the production line raised the same builtin type for
   another reason. Now a builtin type's message must match the production
   message after normalising (ido.prodfix.cause); a missing or
   uncomparable message is PR only; a repository type keeps the old rule.
2. LOW: language_problem compared the suffix case-insensitively, unlike the
   runner and the binding: "x.PY" is now refused.
3. LOW: the node runner counts the stack header from err.stack itself (up
   to the first "\\n    at "), not from the current err.message.
4. VET_VERSION is 5: proofs made before the cause check stay PR only.

No network, no model spend: canned records and (when the host has them) the
real Landlock jail with a tiny local repository.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ido.prodfix.cause import MAX_CAUSE_MESSAGE, cause_problem, key_literal, repo_defines
from ido.prodfix.crashsite import CrashSite
from ido.prodfix.policy import language_problem
from ido.prodfix.prove import VET_VERSION, prove_fix
from ido.prodfix.sandbox import SandboxConfig, sandbox_problem
from ido.prodfix.worker import proven_from
from ido.proof.runners import RunRecord
from tests.integration.test_prodfix_fix7 import _prove_with, _tarball
from tests.integration.test_prodfix_flow import repro_records

NODE_RUNNER = Path(__file__).resolve().parents[2] / "src/ido/proof/support/ido_proof_node_run.mjs"
JAIL = SandboxConfig(timeout_s=60)
needs_jail = pytest.mark.skipif(bool(sandbox_problem(JAIL)), reason="Landlock jail unavailable")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _rec(qualname: str, message: str, *, exc_type: str = "") -> RunRecord:
    return RunRecord(
        test="t::x",
        phase="call",
        outcome="failed",
        exc_type=exc_type or qualname.rsplit(".", 1)[-1],
        exc_qualname=qualname,
        message=message,
    )


def _py(prod: str | None, qualname: str, message: str, root: Path = Path("/nonexistent")) -> str:
    return cause_problem(prod, _rec(qualname, message), root, javascript=False)


# --- 1a. the message rules ----------------------------------------------------------------


class TestKeyError:
    def test_the_same_string_key(self) -> None:
        assert _py("'sku-1'", "builtins.KeyError", "'sku-1'") == ""

    def test_double_quotes_and_escapes_read_as_the_same_key(self) -> None:
        assert _py('"it\'s"', "builtins.KeyError", '"it\'s"') == ""
        assert _py("'it\\'s'", "builtins.KeyError", '"it\'s"') == ""

    def test_another_string_key(self) -> None:
        assert "not the production key" in _py("'sku-1'", "builtins.KeyError", "'sku-2'")

    def test_an_int_where_production_had_a_string(self) -> None:
        problem = _py("'sku-1'", "builtins.KeyError", "5")
        assert "is a int, the production key is a str" in problem

    def test_the_same_int_key_and_another(self) -> None:
        assert _py("42", "builtins.KeyError", "42") == ""
        assert "not the production key" in _py("42", "builtins.KeyError", "-42")

    def test_other_literal_types_compare_on_type(self) -> None:
        assert _py("('a', 1)", "builtins.KeyError", "(2, 3)") == ""
        assert "is a NoneType" in _py("('a', 1)", "builtins.KeyError", "None")

    def test_an_unreadable_key_is_pr_only(self) -> None:
        assert "cannot be read" in _py("<Sku object at 0x1>", "builtins.KeyError", "'x'")
        assert "cannot be read" in _py("'x'", "builtins.KeyError", "<Sku object at 0x1>")

    def test_the_literal_reader_never_evaluates(self) -> None:
        assert key_literal("__import__('os').system('true')") is None
        assert key_literal("'\\x41'") is None  # escapes it does not know: unreadable
        assert key_literal("'a'") == ("str", "a")
        assert key_literal("True") == ("bool", None)


class TestNamesTypes:
    def test_the_same_type_names(self) -> None:
        msg = "'NoneType' object is not subscriptable"
        assert _py(msg, "builtins.TypeError", msg) == ""

    def test_another_type_name(self) -> None:
        problem = _py(
            "'NoneType' object is not subscriptable",
            "builtins.TypeError",
            "'int' object is not subscriptable",
        )
        assert "names other operands" in problem

    def test_operands_must_match_in_order(self) -> None:
        prod = "unsupported operand type(s) for +: 'int' and 'str'"
        assert "names other" in _py(prod, "builtins.TypeError", prod.replace("'int'", "'float'"))
        swapped = "unsupported operand type(s) for +: 'str' and 'int'"
        assert "names other" in _py(prod, "builtins.TypeError", swapped)

    def test_the_same_names_in_another_message(self) -> None:
        problem = _py(
            "'int' object is not iterable", "builtins.TypeError", "'int' object is not callable"
        )
        assert "not the production message" in problem

    def test_attribute_and_type_names(self) -> None:
        prod = "'NoneType' object has no attribute 'total'"
        assert _py(prod, "builtins.AttributeError", prod) == ""
        other = "'NoneType' object has no attribute 'items'"
        assert "names other" in _py(prod, "builtins.AttributeError", other)

    def test_a_type_prefix_and_whitespace_are_normalised(self) -> None:
        msg = "'NoneType' object is not subscriptable"
        assert _py("TypeError:  " + msg + "\n", "builtins.TypeError", msg) == ""


class TestMaskedTypes:
    def test_numbers_are_masked(self) -> None:
        same = "list index out of range"
        assert _py(same, "builtins.IndexError", same) == ""
        assert (
            _py("index 7 is out of bounds", "builtins.IndexError", "index 2 is out of bounds") == ""
        )

    def test_other_text_is_another_cause(self) -> None:
        problem = _py("list index out of range", "builtins.IndexError", "tuple index out of range")
        assert "numbers masked" in problem
        problem = _py("division by zero", "builtins.ZeroDivisionError", "float modulo")
        assert "not the production message" in problem


class TestUncomparable:
    def test_a_missing_production_message_is_pr_only(self) -> None:
        for prod in (None, "", "   "):
            assert "no ZeroDivisionError message" in _py(
                prod, "builtins.ZeroDivisionError", "division by zero"
            )

    def test_a_long_production_message_is_pr_only(self) -> None:
        long = "x" * (MAX_CAUSE_MESSAGE + 1)
        assert "too long" in _py(long, "builtins.IndexError", long[:300])

    def test_another_builtin_type_is_pr_only(self) -> None:
        assert "cannot be compared" in _py("bad", "builtins.ValueError", "bad")

    def test_a_type_from_outside_the_repository_is_pr_only(self, tmp_path: Path) -> None:
        msg = "Expecting value"
        problem = _py(msg, "json.decoder.JSONDecodeError", msg, tmp_path)
        assert "not defined in the repository" in problem

    def test_a_python_record_without_a_qualified_name_is_pr_only(self) -> None:
        rec = _rec("", "'a'", exc_type="KeyError")
        assert "no qualified type" in cause_problem("'a'", rec, Path("/x"), javascript=False)


class TestRepositoryTypes:
    def test_a_repository_type_keeps_the_old_rule(self, tmp_path: Path) -> None:
        (tmp_path / "shop").mkdir()
        assert repo_defines("shop.errors.PaymentError", tmp_path)
        assert _py(None, "shop.errors.PaymentError", "anything", tmp_path) == ""

    def test_a_src_layout_and_a_single_module(self, tmp_path: Path) -> None:
        (tmp_path / "src/shop").mkdir(parents=True)
        (tmp_path / "errors.py").write_text("", encoding="utf-8")
        assert repo_defines("shop.PaymentError", tmp_path)
        assert repo_defines("errors.PaymentError", tmp_path)
        assert not repo_defines("PaymentError", tmp_path)
        assert not repo_defines("../x.E", tmp_path)


class TestJavaScriptLabel:
    def test_a_runtime_type_compares_masked_text(self) -> None:
        msg = "Cannot read properties of undefined (reading 'reduce')"
        rec = _rec("", msg, exc_type="TypeError")
        assert cause_problem(msg, rec, Path("/x"), javascript=True) == ""
        other = _rec("", "x.reduce is not a function", exc_type="TypeError")
        assert cause_problem(msg, other, Path("/x"), javascript=True)

    def test_an_own_error_name_keeps_the_old_rule(self) -> None:
        rec = _rec("", "whatever", exc_type="CartError")
        assert cause_problem(None, rec, Path("/x"), javascript=True) == ""


# --- 1b. prove_fix: same line, same type, other cause -------------------------------------


class TestProveFixCause:
    def test_the_production_cause_reproduces(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd))
        assert proof.reproduces_error and proof.regression_proven
        assert proof.cause_problem == ""

    def test_another_message_at_the_crash_line_is_not_proven(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd), error_message="float division by zero")
        assert proof.failed_before and not proof.reproduces_error
        assert not proof.regression_proven
        assert "not the production message" in proof.cause_problem
        assert proof.crash_problem == ""
        ok, why = proven_from(proof.to_dict())
        assert not ok and "for another cause" in why

    def test_no_production_message_is_not_proven(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd), error_message=None)
        assert not proof.regression_proven
        assert "no ZeroDivisionError message" in proof.cause_problem

    def test_a_repository_type_needs_no_message(self) -> None:
        proof = _prove_with(
            lambda cwd: repro_records(cwd, qualname="shop.errors.PricingError"),
            error_type="shop.errors.PricingError",
            error_message=None,
        )
        assert proof.reproduces_error and proof.regression_proven

    def test_an_old_proof_without_the_cause_check_is_pr_only(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd)).to_dict()
        ok, _ = proven_from({**proof, "vet_version": 4})
        assert not ok


CHECKOUT = (
    "def checkout(order):\n"  # 1
    "    items = order['items']\n"  # 2
    "    return sum(i['price'] for i in items)\n"  # 3
)
CHECKOUT_FIXED = CHECKOUT.replace(
    "    items = order['items']\n",
    "    if order is None:\n        return 0\n    items = order['items']\n",
)
PROD_MESSAGE = "'NoneType' object is not subscriptable"


def _checkout_test(arg: str) -> str:
    return (
        "from shop.checkout import checkout\n"
        "\n"
        "\n"
        "def test_a_missing_order_totals_zero():\n"
        f"    assert checkout({arg}) == 0\n"
    )


@needs_jail
class TestRealJailPythonCause:
    def _prove(self, arg: str):  # noqa: ANN202
        from ido.prodfix.prove import default_runner

        return prove_fix(
            _tarball({"shop/__init__.py": "", "shop/checkout.py": CHECKOUT}),
            fix_path="shop/checkout.py",
            fixed_content=CHECKOUT_FIXED,
            test_path="tests/test_checkout.py",
            test_code=_checkout_test(arg),
            error_type="TypeError",
            test_command=[],
            runner=default_runner(JAIL),
            crash=CrashSite("shop/checkout.py", 2, "checkout", CHECKOUT),
            error_message=PROD_MESSAGE,
        )

    def test_the_production_input_is_proven(self) -> None:
        proof = self._prove("None")
        assert proof.reproduces_error, (proof.crash_problem, proof.cause_problem)
        assert proof.passed_after, proof.after_problem
        assert proof.regression_proven

    def test_a_made_up_int_at_the_same_line_is_not(self) -> None:
        # checkout(5): TypeError at line 2 of checkout, the same crash frame,
        # but "'int' object is not subscriptable": another cause
        proof = self._prove("5")
        assert proof.ran and proof.failed_before, proof.before_output
        assert proof.raised == "builtins.TypeError"
        assert proof.raised_from == "shop/checkout.py:2 in checkout"
        assert proof.crash_problem == ""
        assert not proof.reproduces_error and not proof.regression_proven
        assert "names other operands" in proof.cause_problem


# --- 2. the language gate is case-sensitive -----------------------------------------------


@pytest.mark.parametrize(
    "paths",
    [
        ["shop/Pricing.PY", "tests/test_pricing.py"],
        ["shop/pricing.py", "tests/test_pricing.Py"],
    ],
)
def test_an_upper_case_suffix_is_not_python(paths: list[str]) -> None:
    problem = language_problem(paths)
    assert problem is not None and "Python only" in problem


def test_a_lower_case_suffix_is_python() -> None:
    assert language_problem(["shop/pricing.py", "tests/test_pricing.py"]) is None


# --- 3. the node runner counts the header from err.stack ----------------------------------

_PROBE = """
const m = await import(process.env.RUNNER_URL);
process.exitCode = 0;
function inner(msg) { return new TypeError(msg); }
const changed = inner('one line');
void changed.stack;  // V8 formats the stack on first read: the header is fixed now
changed.message = 'now\\ntwo lines';
const forgedThenCleaned = inner('x\\n    at Cart.total (/repo/src/cart.js:12:5)');
void forgedThenCleaned.stack;
forgedThenCleaned.message = 'x';
const lazy = inner('one line');
lazy.message = 'now\\ntwo lines';  // before the first read: the header has it
const grown = inner('a\\nb\\nc');
const custom = inner('m');
custom.stack = 'wrapped\\nTypeError: m\\n    at fake (/repo/src/x.js:1:1)';
const foreign = inner('m');
foreign.stack = 'TypeError: other\\n    at fake (/repo/src/x.js:1:1)';
const noFrames = inner('m');
noFrames.stack = 'TypeError: m';
const out = {
  changed: m.stackOf(changed),
  forgedThenCleaned: m.stackOf(forgedThenCleaned),
  lazy: m.stackOf(lazy),
  grown: m.stackOf(grown),
  custom: m.stackOf(custom),
  foreign: m.stackOf(foreign),
  noFrames: m.stackOf(noFrames),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def stacks() -> dict:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    done = subprocess.run(  # noqa: S603
        ["node", "--input-type=module", "-e", _PROBE],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        env={"RUNNER_URL": NODE_RUNNER.as_uri(), "PATH": "/usr/bin:/bin:/usr/local/bin"},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@needs_node
class TestNodeHeader:
    def test_a_message_changed_after_capture_gives_no_stack(self, stacks: dict) -> None:
        assert stacks["changed"] == []

    def test_a_stack_shaped_by_the_test_can_still_forge_so_js_never_merges(
        self, stacks: dict
    ) -> None:
        # a test can still build a stack whose header and message agree and
        # whose first "at" line is made up: err.stack is text. This is the
        # known limit (docs/prodfix.md) and why JavaScript stays PR only
        assert stacks["forgedThenCleaned"][0]["function"] == "Cart.total"
        assert language_problem(["src/cart.js", "test/cart.test.js"]) is not None

    def test_a_message_changed_before_the_first_read_is_fine(self, stacks: dict) -> None:
        got = stacks["lazy"]
        assert got and got[0]["function"] == "inner"

    def test_a_multiline_header_is_cut_at_the_first_frame(self, stacks: dict) -> None:
        got = stacks["grown"]
        assert got and got[0]["function"] == "inner" and got[0]["line"] > 0

    def test_header_lines_are_counted_from_the_stack(self, stacks: dict) -> None:
        # two header lines, a one-line message: the cut is at the first frame
        assert stacks["custom"] == [{"file": "/repo/src/x.js", "line": 1, "function": "fake"}]

    def test_a_header_without_the_message_gives_no_stack(self, stacks: dict) -> None:
        assert stacks["foreign"] == []

    def test_a_stack_without_frames_gives_none(self, stacks: dict) -> None:
        assert stacks["noFrames"] == []


# --- 4. the rule version ------------------------------------------------------------------


def test_vet_version_is_5() -> None:
    assert VET_VERSION == 5
