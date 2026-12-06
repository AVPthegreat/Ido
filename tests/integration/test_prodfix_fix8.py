"""Regression tests for fix 8 of PR #39.

1. MEDIUM: the raise site was never tied to the production crash. A vetted
   test could pass a bad literal into any repository function, or call a
   helper such as tests/factories.py, and still "reproduce". Now the
   innermost repository frame (not a test or test-tree file) must be the
   production crash frame's file and function, with its line inside that
   function's range after the fix (ido.prodfix.crashsite).
2. MEDIUM: V8 stacks list the innermost frame first; JS was read the Python
   way and never reproduced. JS stacks are read innermost first now (real
   jail positive and negative below).
3. LOW: IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS >= 280 put the vetting deadline
   before the job's start: refused at settings load.
4. LOW: passed_after needs a nonce-checked passing call record and no skip
   or xfail, not only exit 0.
5. LOW: tree_fingerprint reads only regular files (a FIFO named *.py never
   blocks).

No network, no model spend: canned runners and (when the host has them) the
real Landlock jail with python / node and a tiny local repository.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from ido.core.config import Settings
from ido.prodfix.config import sandbox_timeout_problem
from ido.prodfix.crashsite import (
    CrashSite,
    bind,
    innermost_repo_frame,
    is_repo_code,
    js_function_range,
    map_line,
    normal_function,
    python_function_range,
)
from ido.prodfix.prove import GENERIC_ERROR_TYPES, VET_VERSION, passed_cleanly, prove_fix
from ido.prodfix.sandbox import RunResult, SandboxConfig, sandbox_problem
from ido.prodfix.worker import proven_from
from ido.proof.runners import RunRecord, StackFrame, parse_records
from ido.proof.stage import tree_fingerprint
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_fix7 import CRASH, SHOP, TEST_PATH, _prove_with, _tarball
from tests.integration.test_prodfix_flow import PASS_RECORDS, PRICING, passed, repro_records

client = flow.client
prodfix_env = flow.prodfix_env

FIXED = (
    "def average_order_value(orders):\n"
    "    if not orders:\n"
    "        return 0.0\n"
    '    total = sum(o["amount"] for o in orders)\n'
    "    return total / len(orders)\n"
)


def _frames(root: Path, *spec: tuple[str, int, str]) -> list[StackFrame]:
    """Innermost first; a relative file is put inside `root`."""
    return [
        StackFrame(f if f.startswith(("/", "node:")) else str(root / f), n, fn) for f, n, fn in spec
    ]


def _bind(root: Path, stack: list[StackFrame], crash: CrashSite | None = CRASH, **kw):  # noqa: ANN003, ANN202
    (root / "shop").mkdir(exist_ok=True)
    (root / "shop/pricing.py").write_text(kw.pop("base", PRICING), encoding="utf-8")
    return bind(
        stack,
        root=root,
        test_path=kw.pop("test_path", TEST_PATH),
        crash=crash,
        fix_path=kw.pop("fix_path", "shop/pricing.py"),
        fixed_content=kw.pop("fixed", FIXED),
    )


TEST_FRAME = (TEST_PATH, 5, "test_empty_orders_do_not_crash")
PARSE = "\n\ndef parse(x):\n    return int(x)\n"


# --- 1. the raise site is the production crash site -------------------------------------


class TestHelpers:
    @pytest.mark.parametrize(
        ("raw", "want"),
        [
            ("total", "total"),
            ("Cart.total", "total"),
            ("Object.total", "total"),
            ("async total", "total"),
            ("new Cart", "Cart"),
            ("Object.total [as sum]", "total"),
        ],
    )
    def test_normal_function(self, raw: str, want: str) -> None:
        assert normal_function(raw) == want

    @pytest.mark.parametrize(
        ("path", "repo"),
        [
            ("shop/pricing.py", True),
            ("web/cart.js", True),
            ("tests/factories.py", False),
            ("shop/fixtures/data.py", False),
            ("shop/test_pricing.py", False),
            ("web/cart.test.js", False),
            ("node_modules/x/index.js", False),
            ("lib/site-packages/x.py", False),
        ],
    )
    def test_is_repo_code(self, path: str, repo: bool) -> None:
        assert is_repo_code(path) is repo

    def test_map_line(self) -> None:
        assert map_line(PRICING, PRICING, 3) == 3
        assert map_line(PRICING, FIXED, 1) == 1
        assert map_line(PRICING, FIXED, 3) == 5  # moved down by the inserted guard
        rewritten = PRICING.replace(
            "return total / len(orders)", "return total / max(1, len(orders))"
        )
        assert map_line(PRICING, rewritten, 3) == 3  # a changed line: its replacement
        deleted = "\n".join(PRICING.splitlines()[:2]) + "\n"
        assert map_line(PRICING, deleted, 3) == 2  # deleted: the line before the gap

    def test_python_function_range(self) -> None:
        src = "import x\n\n\n@dec\ndef f(a):\n    def g():\n        return 1\n    return g()\n"
        assert python_function_range(src, "f", 8) == (4, 8)
        assert python_function_range(src, "g", 7) == (6, 7)
        assert python_function_range(src, "f", 1) is None
        assert python_function_range("def (:\n", "f", 1) is None

    def test_js_function_range(self) -> None:
        src = (
            "export function total(cart) {\n"  # 1
            "  const s = '}';\n"  # 2
            "  return cart.items.reduce((a, b) => a + b.price, 0);\n"  # 3
            "}\n"  # 4
            "class Cart {\n"  # 5
            "  label(x) {\n"  # 6
            "    return x.name; // }\n"  # 7
            "  }\n"  # 8
            "}\n"  # 9
            "export const sum = (xs) => {\n"  # 10
            "  return xs.length;\n"  # 11
            "};\n"  # 12
            "export const one = (x) => x.a;\n"  # 13
        )
        assert js_function_range(src, "total", 3) == (1, 4)
        assert js_function_range(src, "label", 7) == (6, 8)
        assert js_function_range(src, "sum", 11) == (10, 12)
        assert js_function_range(src, "one", 13) is None  # expression body: not bound
        assert js_function_range(src, "total", 7) is None


class TestBind:
    def test_the_crash_site_binds(self, tmp_path: Path) -> None:
        stack = _frames(tmp_path, ("shop/pricing.py", 3, "average_order_value"), TEST_FRAME)
        b = _bind(tmp_path, stack)
        assert b.ok, b.problem
        assert b.where == "shop/pricing.py:3 in average_order_value"

    def test_library_frames_inside_are_skipped(self, tmp_path: Path) -> None:
        stack = _frames(
            tmp_path,
            ("/usr/lib/python3.11/json/decoder.py", 1, "decode"),
            ("shop/pricing.py", 3, "average_order_value"),
            TEST_FRAME,
        )
        assert _bind(tmp_path, stack).ok

    def test_a_test_helper_does_not_bind(self, tmp_path: Path) -> None:
        stack = _frames(tmp_path, ("tests/factories.py", 4, "make_order"), TEST_FRAME)
        b = _bind(tmp_path, stack)
        assert not b.ok and "test or library code" in b.problem

    def test_another_repo_function_does_not_bind(self, tmp_path: Path) -> None:
        stack = _frames(tmp_path, ("shop/money.py", 2, "parse_amount"), TEST_FRAME)
        b = _bind(tmp_path, stack)
        assert not b.ok and "production crash is in shop/pricing.py" in b.problem

    def test_another_function_in_the_crash_file_does_not_bind(self, tmp_path: Path) -> None:
        base = PRICING + PARSE
        stack = _frames(tmp_path, ("shop/pricing.py", 7, "parse"), TEST_FRAME)
        b = _bind(tmp_path, stack, base=base, fixed=FIXED + PARSE)
        assert not b.ok and "function parse" in b.problem

    def test_a_line_outside_the_function_does_not_bind(self, tmp_path: Path) -> None:
        # a forged frame: the right name, but a line in another function
        base = PRICING + PARSE
        stack = _frames(tmp_path, ("shop/pricing.py", 7, "average_order_value"), TEST_FRAME)
        b = _bind(tmp_path, stack, base=base, fixed=FIXED + PARSE)
        # fix 9: Python needs the exact crash line, so this is refused earlier
        assert not b.ok and "not the crash line" in b.problem

    def test_no_production_frame_does_not_bind(self, tmp_path: Path) -> None:
        stack = _frames(tmp_path, ("shop/pricing.py", 3, "average_order_value"), TEST_FRAME)
        assert "no production crash frame" in _bind(tmp_path, stack, crash=None).problem
        unnamed = CrashSite("shop/pricing.py", 3, "<module>", PRICING)
        assert "names no function" in _bind(tmp_path, stack, crash=unnamed).problem

    def test_a_crash_line_changed_since_the_deploy_does_not_bind(self, tmp_path: Path) -> None:
        deployed = PRICING.replace("len(orders)", "len(orders) * 1")
        stack = _frames(tmp_path, ("shop/pricing.py", 3, "average_order_value"), TEST_FRAME)
        crash = CrashSite("shop/pricing.py", 3, "average_order_value", deployed)
        assert "does not map to the fix base" in _bind(tmp_path, stack, crash=crash).problem

    def test_lines_shifted_since_the_deploy_still_bind(self, tmp_path: Path) -> None:
        deployed = "import os\n\n" + PRICING  # the crash was at line 5 there
        stack = _frames(tmp_path, ("shop/pricing.py", 3, "average_order_value"), TEST_FRAME)
        crash = CrashSite("shop/pricing.py", 5, "average_order_value", deployed)
        assert _bind(tmp_path, stack, crash=crash).ok

    def test_the_test_raising_or_called_back_does_not_bind(self, tmp_path: Path) -> None:
        assert not _bind(tmp_path, _frames(tmp_path, TEST_FRAME)).ok
        back = _frames(
            tmp_path, TEST_FRAME, ("shop/pricing.py", 3, "average_order_value"), TEST_FRAME
        )
        assert "raised in the test itself" in _bind(tmp_path, back).problem


JS_TEST = "tests/cart.test.mjs"
JS_CRASH = CrashSite("web/cart.mjs", 2, "total", "")


class TestJavaScriptOrder:
    def _where(self, root: Path, *spec: tuple[str, int, str]) -> str:
        found = innermost_repo_frame(_frames(root, *spec), root, JS_TEST, javascript=True)
        return found if isinstance(found, str) else "OK " + found[1]

    def test_innermost_first(self, tmp_path: Path) -> None:
        got = self._where(
            tmp_path,
            ("web/cart.mjs", 2, "total"),
            (JS_TEST, 6, ""),
            ("node:internal/test_runner/test", 1, "Test.run"),
        )
        assert got == "OK web/cart.mjs"

    def test_internal_frames_before_the_repo_frame_are_skipped(self, tmp_path: Path) -> None:
        got = self._where(
            tmp_path,
            ("node:internal/errors", 1, "x"),
            ("web/cart.mjs", 2, "total"),
            (JS_TEST, 6, ""),
        )
        assert got == "OK web/cart.mjs"

    def test_the_old_outermost_first_reading_is_gone(self, tmp_path: Path) -> None:
        # the stack as V8 prints it when the TEST raises after calling the repo:
        # the test frame is innermost, so this is not a reproduction
        got = self._where(tmp_path, (JS_TEST, 7, ""), ("web/cart.mjs", 2, "total"))
        assert "raised in the test itself" in got

    def test_a_library_frame_first_is_refused(self, tmp_path: Path) -> None:
        got = self._where(
            tmp_path,
            ("/usr/lib/node_modules/lodash/index.js", 1, "get"),
            ("web/cart.mjs", 2, "total"),
            (JS_TEST, 6, ""),
        )
        assert "not a repository file" in got


class TestProveFixBinding:
    def test_no_crash_frame_is_pr_only(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd), crash=None)
        assert proof.failed_before and not proof.reproduces_error
        assert "no production crash frame" in proof.crash_problem
        assert not proof.regression_proven

    def test_factory_helper_is_not_a_reproduction(self) -> None:
        def records(cwd: Path) -> tuple[RunRecord, ...]:
            return repro_records(cwd, source="tests/factories.py", line=2, function="make")

        proof = _prove_with(records)
        assert not proof.reproduces_error and "test or library code" in proof.crash_problem

    def test_wrong_function_is_not_a_reproduction(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd, source="shop/money.py", function="p"))
        assert not proof.reproduces_error and not proof.regression_proven
        assert "production crash is in shop/pricing.py" in proof.crash_problem

    def test_crash_site_reproduces(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd))
        assert proof.reproduces_error and proof.regression_proven
        assert proof.crash_site == "shop/pricing.py:3 in average_order_value"
        assert proof.to_dict()["crash_problem"] == ""

    def test_proven_from_names_the_crash_problem(self) -> None:
        proof = {
            "vet_version": VET_VERSION,
            "ran": True,
            "failed_before": True,
            "reproduces_error": False,
            "crash_problem": "raised in shop/money.py",
            "passed_after": True,
        }
        ok, why = proven_from(proof)
        assert not ok and "production crash site" in why and "shop/money.py" in why

    def test_generic_list_is_not_grown(self) -> None:
        assert (
            frozenset({"Error", "Exception", "BaseException", "AssertionError", "RuntimeError"})
            == GENERIC_ERROR_TYPES
        )

    def test_vet_version_is_bumped(self) -> None:
        assert VET_VERSION >= 3  # 4 since fix 9


# --- 4. passed_after from the records --------------------------------------------------


def _ok(*records: RunRecord) -> RunResult:
    return RunResult(0, "", False, "jail", tuple(records), nonce_checked=True)


def _rec(outcome: str, *, xfail: bool = False, phase: str = "call") -> RunRecord:
    return RunRecord(test="t::x", phase=phase, outcome=outcome, xfail=xfail)


class TestPassedAfter:
    def test_a_clean_pass(self) -> None:
        assert passed_cleanly(passed()) == ""

    @pytest.mark.parametrize(
        ("result", "why"),
        [
            (RunResult(0, "1 passed", False, "jail"), "nonce"),
            (RunResult(0, "", False, "jail", (), nonce_checked=True), "no test call passed"),
            (RunResult(1, "", False, "jail", PASS_RECORDS, nonce_checked=True), "exit 0"),
            (RunResult(0, "", True, "jail", PASS_RECORDS, nonce_checked=True), "exit 0"),
            (
                _ok(*PASS_RECORDS, _rec("skipped")),
                "skipped",
            ),
            (
                RunResult(
                    0,
                    "",
                    False,
                    "jail",
                    (*PASS_RECORDS, _rec("skipped", phase="setup")),
                    nonce_checked=True,
                ),
                "skipped",
            ),
            (
                _ok(_rec("passed", xfail=True)),
                "xfail",
            ),
            (
                _ok(*PASS_RECORDS, _rec("failed")),
                "did not pass",
            ),
        ],
    )
    def test_not_clean(self, result: RunResult, why: str) -> None:
        assert why in passed_cleanly(result)

    def test_exit_zero_without_records_is_not_passed_after(self) -> None:
        calls: list[int] = []

        def runner(argv: list[str], cwd: Path) -> RunResult:
            calls.append(1)
            if len(calls) == 1:
                return RunResult(1, "E", False, "jail", repro_records(cwd))
            return RunResult(0, "1 passed", False, "jail")  # exit 0, no records

        proof = prove_fix(
            SHOP,
            fix_path="shop/pricing.py",
            fixed_content=FIXED,
            test_path=TEST_PATH,
            test_code=flow.REGRESSION_TEST,
            error_type="ZeroDivisionError",
            test_command=[],
            runner=runner,
            crash=CRASH,
            error_message="division by zero",
        )
        assert proof.reproduces_error and not proof.passed_after
        assert "nonce" in proof.after_problem and not proof.regression_proven
        ok, why = proven_from(proof.to_dict())
        assert not ok and "did not pass after the fix" in why

    def test_parse_records_reads_stack_and_xfail(self) -> None:
        line = (
            '{"test": "t", "phase": "call", "outcome": "passed", "xfail": true, "nonce": "n",'
            ' "stack": [{"file": "/r/a.py", "line": 3, "function": "f"},'
            ' {"file": 1, "line": "x"}, 5]}'
        )
        (rec,) = parse_records(line, nonce="n")
        assert rec.xfail is True
        assert rec.stack == [StackFrame("/r/a.py", 3, "f"), StackFrame("1", 0, "")]
        assert parse_records(line, nonce="other") == []


# --- 3. the sandbox timeout must leave the job time ------------------------------------


class TestSandboxTimeoutSetting:
    def test_limit(self) -> None:
        assert sandbox_timeout_problem(120) is None
        assert sandbox_timeout_problem(279) is None
        problem = sandbox_timeout_problem(280)
        assert problem and "below 280" in problem
        assert sandbox_timeout_problem(0)

    @pytest.mark.parametrize("value", ["280", "600", "0"])
    def test_settings_refuse_to_load(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        monkeypatch.setenv("IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS", value)
        with pytest.raises(ValidationError, match="IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS"):
            Settings(_env_file=None)  # type: ignore[call-arg]

    def test_settings_accept_a_fitting_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS", "279")
        assert Settings(_env_file=None).prodfix_sandbox_timeout_seconds == 279  # type: ignore[call-arg]


# --- 5. the fingerprint never opens a FIFO ----------------------------------------------


class TestFingerprintFifo:
    def test_fifo_named_py_does_not_block(self, tmp_path: Path) -> None:
        (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
        os.mkfifo(tmp_path / "trap.py")
        out: list[str] = []
        worker = threading.Thread(
            target=lambda: out.append(tree_fingerprint(tmp_path)), daemon=True
        )
        worker.start()
        worker.join(10)
        if worker.is_alive():  # unblock the reader so the thread can end
            fd = os.open(tmp_path / "trap.py", os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            pytest.fail("tree_fingerprint blocked on a FIFO")
        assert out and len(out[0]) == 64

    def test_regular_py_is_still_hashed(self, tmp_path: Path) -> None:
        (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
        reads: list[Path] = []
        real = Path.read_bytes

        def spy(self: Path) -> bytes:
            reads.append(self)
            return real(self)

        mp = pytest.MonkeyPatch()
        mp.setattr(Path, "read_bytes", spy)
        try:
            tree_fingerprint(tmp_path)
        finally:
            mp.undo()
        assert reads == [tmp_path / "m.py"]


# --- the real jail: python and javascript, right site and wrong site ----------------------


JAIL = SandboxConfig(timeout_s=60)
needs_jail = pytest.mark.skipif(bool(sandbox_problem(JAIL)), reason="Landlock jail unavailable")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

CART = (
    "export function total(cart) {\n"
    "  return cart.items.reduce((sum, it) => sum + it.price, 0);\n"
    "}\n"
    "\n"
    "export function label(cart) {\n"
    "  return cart.name.toUpperCase();\n"
    "}\n"
)
CART_FIXED = CART.replace("cart.items.reduce", "(cart.items ?? []).reduce")
JS_RIGHT_SITE = (
    "import { test } from 'node:test';\n"
    "import assert from 'node:assert/strict';\n"
    "import { total } from '../web/cart.mjs';\n"
    "\n"
    "test('a cart without items totals zero', () => {\n"
    "  assert.strictEqual(total({}), 0);\n"
    "});\n"
)
JS_WRONG_SITE = (
    "import { test } from 'node:test';\n"
    "import assert from 'node:assert/strict';\n"
    "import { label } from '../web/cart.mjs';\n"
    "\n"
    "test('a cart without a name has a label', () => {\n"
    "  assert.strictEqual(label({}), '');\n"
    "});\n"
)


@needs_jail
@needs_node
class TestRealJailJavaScript:
    def _prove(self, test_code: str):  # noqa: ANN202
        from ido.prodfix.prove import default_runner

        return prove_fix(
            _tarball({"web/cart.mjs": CART}),
            fix_path="web/cart.mjs",
            fixed_content=CART_FIXED,
            test_path=JS_TEST,
            test_code=test_code,
            error_type="TypeError",
            test_command=[],
            runner=default_runner(JAIL),
            crash=CrashSite("web/cart.mjs", 2, "total", CART),
            error_message="Cannot read properties of undefined (reading 'reduce')",
        )

    def test_the_crash_site_reproduces(self) -> None:
        proof = self._prove(JS_RIGHT_SITE)
        assert proof.ran and proof.failed_before, proof.before_output
        assert proof.reproduces_error, (proof.crash_problem, proof.before_output)
        assert proof.raised == "TypeError"
        assert proof.raised_from == "web/cart.mjs:2 in total"
        assert proof.passed_after, (proof.after_problem, proof.after_output)
        assert proof.test_vetted, proof.vet_problem
        assert proof.regression_proven

    def test_the_wrong_site_does_not_reproduce(self) -> None:
        # the same type, from repository code, but label(), not total()
        proof = self._prove(JS_WRONG_SITE)
        assert proof.failed_before, proof.before_output
        assert proof.raised == "TypeError"
        assert not proof.reproduces_error and not proof.regression_proven
        assert "raised in function label" in proof.crash_problem, proof.crash_problem


ERRORS = "class PaymentError(Exception):\n    pass\n"
CHARGE = (
    "from shop.errors import PaymentError\n\n\n"
    "def charge(amount):\n"
    "    if amount <= 0:\n"
    "        raise PaymentError('bad amount')\n"
    "    return amount\n\n\n"
    "def refund(amount):\n"
    "    if amount <= 0:\n"
    "        raise PaymentError('bad refund')\n"
    "    return -amount\n"
)
CHARGE_FIXED = CHARGE.replace("raise PaymentError('bad amount')", "return 0")


@needs_jail
class TestRealJailPython:
    def _prove(self, test_code: str):  # noqa: ANN202
        from ido.prodfix.prove import default_runner

        tree = {"shop/__init__.py": "", "shop/errors.py": ERRORS, "shop/charge.py": CHARGE}
        return prove_fix(
            _tarball(tree),
            fix_path="shop/charge.py",
            fixed_content=CHARGE_FIXED,
            test_path="tests/test_charge.py",
            test_code=test_code,
            error_type="shop.errors.PaymentError",
            test_command=[],
            runner=default_runner(JAIL),
            crash=CrashSite("shop/charge.py", 6, "charge", CHARGE),
        )

    def test_a_bad_literal_into_another_function_does_not_reproduce(self) -> None:
        code = (
            "from shop.charge import refund\n\n\n"
            "def test_refund_zero():\n"
            "    assert refund(0) == 0\n"
        )
        proof = self._prove(code)
        assert proof.failed_before and proof.raised == "shop.errors.PaymentError"
        assert not proof.reproduces_error and "function refund" in proof.crash_problem

    def test_a_skipped_test_after_the_fix_is_not_passed_after(self) -> None:
        code = (
            "import pytest\n"
            "from shop.charge import charge\n\n\n"
            "def test_zero_amount_does_not_raise():\n"
            "    assert charge(0) == 0\n\n\n"
            "@pytest.mark.skip(reason='later')\n"
            "def test_later():\n"
            "    assert False\n"
        )
        proof = self._prove(code)
        assert proof.reproduces_error, (proof.crash_problem, proof.before_output)
        assert not proof.passed_after and "skipped" in proof.after_problem, proof.after_output
        assert not proof.regression_proven

    def test_an_xfail_after_the_fix_is_not_passed_after(self) -> None:
        code = (
            "import pytest\n"
            "from shop.charge import charge\n\n\n"
            "def test_zero_amount_does_not_raise():\n"
            "    assert charge(0) == 0\n\n\n"
            "@pytest.mark.xfail(reason='known')\n"
            "def test_known():\n"
            "    assert False\n"
        )
        proof = self._prove(code)
        assert not proof.passed_after and "xfail" in proof.after_problem, proof.after_output
