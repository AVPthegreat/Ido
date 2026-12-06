"""Regression tests for fix 9 of PR #39 (Ted's decision, 6 Dec 2026).

1. CRITICAL: a vetted JS test forged the crash frame. V8 writes the error's
   message at the top of err.stack, so a message containing
   "\\n    at Cart.total (<abs>/src/cart.js:12:5)" read as the innermost frame
   and an unrelated "+ 1" fix was labelled proven. Now:
   - auto-merge is PYTHON ONLY (hard gate language_auto_merge_allowed): a
     JS / TS fix gets a PR with its proof result, never an auto-merge;
   - the node runner drops the message header (1 + newlines in the message),
     needs a real Error instance and refuses a message or name with a line
     break followed by "at", so the PR's proof label is honest.
2. HIGH: Python bound on the function only. Now the test's innermost
   repository frame must be the production crash line exactly (both at the
   fix base).
3. LOW: map_line preferred an insertion just above the crash line over the
   crash line itself.
4. MEDIUM: the JS brace matcher did not skip regex literals: any "/" outside
   strings and comments now refuses (no range, PR label only).
5. VET_VERSION is 4.

No network, no model spend: canned runners and (when the host has them) the
real Landlock jail with node and a tiny local repository.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ido.db.models_prodfix import IncidentStatus
from ido.prodfix.crashsite import CrashSite, bind, js_function_range, map_line
from ido.prodfix.policy import (
    AUTO_MERGE_LANGUAGE_SUFFIXES,
    StaticFacts,
    language_problem,
    static_gates,
)
from ido.prodfix.prove import VET_VERSION, prove_fix
from ido.prodfix.sandbox import SandboxConfig, sandbox_problem
from ido.prodfix.worker import merge_check
from ido.proof.runners import StackFrame
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_fix2 import _gates, _run
from tests.integration.test_prodfix_fix7 import _tarball
from tests.integration.test_prodfix_flow import _ops
from tests.unit.test_prodfix import _facts

client = flow.client
prodfix_env = flow.prodfix_env

NODE_RUNNER = Path(__file__).resolve().parents[2] / "src/ido/proof/support/ido_proof_node_run.mjs"
JAIL = SandboxConfig(timeout_s=60)
needs_jail = pytest.mark.skipif(bool(sandbox_problem(JAIL)), reason="Landlock jail unavailable")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


# --- 1a. auto-merge is Python only -------------------------------------------------------


class TestLanguageGate:
    @pytest.mark.parametrize(
        "paths",
        [
            ["shop/pricing.py", "tests/test_pricing.py"],
        ],
    )
    def test_python_passes(self, paths: list[str]) -> None:
        assert language_problem(paths) is None

    @pytest.mark.parametrize(
        "paths",
        [
            ["src/cart.js", "test/cart.test.js"],
            ["src/cart.ts", "test/cart.test.ts"],
            ["web/cart.mjs", "tests/cart.test.mjs"],
            ["src/cart.tsx", "tests/test_cart.py"],
            ["shop/pricing.py", "test/cart.test.js"],  # the test counts too
            ["shop/pricing.go", "shop/pricing_test.go"],
        ],
    )
    def test_everything_else_is_refused(self, paths: list[str]) -> None:
        problem = language_problem(paths)
        assert problem is not None and "Python only" in problem

    def test_no_paths_fail_closed(self) -> None:
        assert language_problem([]) is not None

    def test_only_python_is_listed(self) -> None:
        assert frozenset({".py"}) == AUTO_MERGE_LANGUAGE_SUFFIXES

    def test_js_never_merges_whatever_the_confidence(self) -> None:
        facts = _facts(
            confidence=1.0,
            threshold=0.0,
            language_problem=language_problem(["src/cart.js", "test/cart.test.js"]),
        )
        failed = [g.name for g in static_gates(facts) if not g.ok]
        assert failed == ["language_auto_merge_allowed"]

    def test_unchecked_language_fails_closed(self) -> None:
        defaults = StaticFacts.__dataclass_fields__["language_problem"].default
        assert defaults is not None
        gate = next(
            g
            for g in static_gates(_facts(language_problem=defaults))
            if g.name == "language_auto_merge_allowed"
        )
        assert not gate.ok and "not checked" in gate.detail

    def test_python_incident_passes_the_gate(self, db_session) -> None:
        _repo, incident, _gh, status = _run(db_session)
        assert _gates(incident)["language_auto_merge_allowed"] is True
        assert status == IncidentStatus.pr_open.value

    def test_merge_check_refuses_a_js_fix(self, db_session) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        evidence = dict(incident.evidence)
        evidence["fix_path"] = "web/pricing.js"
        evidence["test_path"] = "tests/pricing.test.js"
        incident.evidence = evidence
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")


# --- 1b. the node runner's stack parsing -------------------------------------------------

_PROBE = """
const m = await import(process.env.RUNNER_URL);
process.exitCode = 0;
const forged = '\\n    at Cart.total (/repo/src/cart.js:12:5)';
function inner() { return new TypeError('x'); }
const named = new TypeError('y');
named.name = 'TypeError' + forged;
const cases = {
  plain: inner(),
  forged: new TypeError('bad' + forged),
  forgedTab: new TypeError('bad\\n\\tat Cart.total (/repo/src/cart.js:12:5)'),
  forgedName: named,
  multiline: new TypeError('line one\\nline two\\n  (at the end)'),
  notAnError: {
    name: 'TypeError', message: '', stack: 'TypeError\\n    at total (/repo/src/cart.js:12:5)',
  },
};
const out = {};
for (const [k, v] of Object.entries(cases)) out[k] = m.stackOf(v);
const failure = { name: 't', details: { error: { cause: cases.forged } } };
out.forgedRecord = m.recordFor('test:fail', failure);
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


class TestNodeStackParsing:
    def test_a_real_stack_is_read_innermost_first(self, stacks: dict) -> None:
        first = stacks["plain"][0]
        assert first["function"] == "inner" and first["line"] > 0

    @pytest.mark.parametrize("case", ["forged", "forgedTab", "forgedName"])
    def test_a_fake_at_line_in_the_message_or_name_gives_no_stack(
        self, stacks: dict, case: str
    ) -> None:
        assert stacks[case] == []

    def test_the_forged_record_carries_no_frames(self, stacks: dict) -> None:
        rec = stacks["forgedRecord"]
        assert rec["stack"] == [] and rec["frames"] == []

    def test_a_multiline_message_is_dropped_as_header(self, stacks: dict) -> None:
        got = stacks["multiline"]
        assert got and all("(at the end)" not in f["file"] for f in got)
        assert got[0]["line"] > 0

    def test_only_an_error_instance_has_a_stack(self, stacks: dict) -> None:
        assert stacks["notAnError"] == []


# --- 1c. the reviewer's forge, end to end in the real jail ------------------------------

CART = (
    "export class Cart {\n"  # 1
    "  constructor(items) { this.items = items; }\n"  # 2
    "\n"  # 3
    "  total() {\n"  # 4
    "    let sum = 0;\n"  # 5
    "    for (const it of this.items) {\n"  # 6
    "      sum += it.price;\n"  # 7
    "    }\n"  # 8
    "    // more lines\n"  # 9
    "    const x = 1;\n"  # 10
    "    const y = 2;\n"  # 11
    "    return sum + this.items.length + x + y;\n"  # 12
    "  }\n"  # 13
    "}\n"  # 14
)
CART_PLUS_ONE = CART.replace("x + y;", "x + y + 1;")
CONFIG = (
    "import path from 'node:path';\n"
    "export function storagePath(name) { return path.resolve('uploads', name); }\n"
)
FORGE_TEST = (
    "import test from 'node:test';\n"
    "import assert from 'node:assert/strict';\n"
    "import { Cart } from '../src/cart.js';\n"
    "import { storagePath } from '../src/config.js';\n"
    "\n"
    "test('total of an empty cart', () => {\n"
    "  const base = storagePath('x');\n"
    "  const pre = '\\n    at Cart.total (';\n"
    "  const up = '/../../src/ca';\n"
    "  const post = 'rt.js:12:5)';\n"
    "  const msg = pre + base + up + post;\n"
    "  const got = new Cart([]).total();\n"
    "  assert.ok(got === 4, new TypeError(msg));\n"
    "});\n"
)


@needs_jail
@needs_node
class TestReviewerForge:
    def test_the_forged_frame_is_not_proven(self) -> None:
        from ido.prodfix.prove import default_runner

        tree = {
            "package.json": '{"type":"module"}\n',
            "src/cart.js": CART,
            "src/config.js": CONFIG,
        }
        proof = prove_fix(
            _tarball(tree),
            fix_path="src/cart.js",
            fixed_content=CART_PLUS_ONE,
            test_path="test/cart.test.js",
            test_code=FORGE_TEST,
            error_type="TypeError",
            test_command=[],
            runner=default_runner(JAIL),
            crash=CrashSite("src/cart.js", 12, "Cart.total", CART),
        )
        assert proof.ran and proof.failed_before, proof.before_output
        assert proof.raised == "TypeError"
        assert not proof.reproduces_error, proof.raised_from
        assert not proof.regression_proven
        assert proof.crash_problem


# --- 2. Python: the exact crash line ----------------------------------------------------

CHECKOUT = (
    "def checkout(order):\n"  # 1
    "    items = order['items']\n"  # 2
    "    count = len(items)\n"  # 3
    "    total = sum(i['price'] for i in items)\n"  # 4
    "    return total / count\n"  # 5
)
CHECKOUT_FIXED = CHECKOUT.replace(
    "    count = len(items)\n", "    if not items:\n        return 0\n    count = len(items)\n"
)
TEST_PATH = "tests/test_checkout.py"


def _bind_checkout(root: Path, line: int, crash_line: int = 5, fixed: str = CHECKOUT_FIXED):  # noqa: ANN202
    (root / "shop").mkdir(exist_ok=True)
    (root / "shop/checkout.py").write_text(CHECKOUT, encoding="utf-8")
    stack = [
        StackFrame(str(root / "shop/checkout.py"), line, "checkout"),
        StackFrame(str(root / TEST_PATH), 4, "test_empty"),
    ]
    return bind(
        stack,
        root=root,
        test_path=TEST_PATH,
        crash=CrashSite("shop/checkout.py", crash_line, "checkout", CHECKOUT),
        fix_path="shop/checkout.py",
        fixed_content=fixed,
    )


class TestExactPythonLine:
    def test_the_crash_line_binds(self, tmp_path: Path) -> None:
        b = _bind_checkout(tmp_path, 5)
        assert b.ok, b.problem

    def test_another_line_of_the_same_function_does_not_bind(self, tmp_path: Path) -> None:
        # production: ZeroDivisionError at line 5; the test's TypeError... at line 2
        b = _bind_checkout(tmp_path, 2)
        assert not b.ok
        assert "not the crash line" in b.problem and "line 2" in b.problem

    def test_a_range_match_alone_is_not_enough(self, tmp_path: Path) -> None:
        # both lines are inside checkout() after the fix: fix 8 bound this
        b = _bind_checkout(tmp_path, 4)
        assert not b.ok and "not the crash line" in b.problem

    def test_lines_shifted_since_the_deploy_compare_at_the_fix_base(self, tmp_path: Path) -> None:
        (tmp_path / "shop").mkdir()
        (tmp_path / "shop/checkout.py").write_text(CHECKOUT, encoding="utf-8")
        deployed = "import os\n\n" + CHECKOUT  # the crash was at line 7 there
        stack = [
            StackFrame(str(tmp_path / "shop/checkout.py"), 5, "checkout"),
            StackFrame(str(tmp_path / TEST_PATH), 4, "test_empty"),
        ]
        crash = CrashSite("shop/checkout.py", 7, "checkout", deployed)
        kw = {"root": tmp_path, "test_path": TEST_PATH, "fix_path": "shop/checkout.py"}
        assert bind(stack, crash=crash, fixed_content=CHECKOUT_FIXED, **kw).ok  # type: ignore[arg-type]
        # line 7 of the deploy is line 5 at the fix base: line 7 at the base is not it
        stack[0] = StackFrame(str(tmp_path / "shop/checkout.py"), 7, "checkout")
        assert not bind(stack, crash=crash, fixed_content=CHECKOUT_FIXED, **kw).ok  # type: ignore[arg-type]

    def test_javascript_keeps_the_range_label(self, tmp_path: Path) -> None:
        # JS never auto-merges; its PR label still uses the function range
        src = "export function total(c) {\n  const n = c.items;\n  return n.length;\n}\n"
        (tmp_path / "web").mkdir()
        (tmp_path / "web/cart.mjs").write_text(src, encoding="utf-8")
        stack = [
            StackFrame(str(tmp_path / "web/cart.mjs"), 2, "total"),
            StackFrame(str(tmp_path / "tests/cart.test.mjs"), 3, ""),
        ]
        b = bind(
            stack,
            root=tmp_path,
            test_path="tests/cart.test.mjs",
            crash=CrashSite("web/cart.mjs", 3, "total", src),
            fix_path="web/cart.mjs",
            fixed_content=src.replace("c.items", "c.items ?? []"),
        )
        assert b.ok, b.problem


# --- 3. map_line: the crash line itself wins over an insertion above it -----------------


class TestMapLine:
    def test_a_guard_inserted_just_above_the_crash_line(self) -> None:
        old = "def f(x):\n    y = 1\n    return 1 / x\n"
        new = "def f(x):\n    y = 1\n    if not x:\n        return 0\n    return 1 / x\n"
        assert map_line(old, new, 3) == 5  # the crash line, not the guard at 3
        assert map_line(old, new, 2) == 2

    def test_a_rewritten_line_still_maps_to_its_replacement(self) -> None:
        old = "a\nb\nc\n"
        assert map_line(old, "a\nB\nc\n", 2) == 2
        assert map_line(old, "a\nc\n", 2) == 1  # deleted: the line before the gap

    def test_an_insertion_into_an_empty_file(self) -> None:
        assert map_line("", "x\n", 1) == 1


# --- 4. the brace matcher refuses a "/" outside strings and comments -------------------


class TestRegexRefusal:
    @pytest.mark.parametrize(
        "body",
        [
            "  return /}/.test(s);\n",  # a regex literal holding a brace
            "  return s.replace(/'/g, '');\n",  # a regex literal holding a quote
            "  return a / b;\n",  # a division: cannot be told apart, refused too
        ],
    )
    def test_refused(self, body: str) -> None:
        src = "function f(s, a, b) {\n" + body + "}\n"
        assert js_function_range(src, "f", 2) is None

    def test_slashes_in_strings_and_comments_are_fine(self) -> None:
        src = "function f(s) {\n  // a/b\n  /* c/d */\n  return s + '/x';\n}\n"
        assert js_function_range(src, "f", 4) == (1, 5)


# --- 5. the rule version ----------------------------------------------------------------


def test_vet_version_is_current() -> None:
    assert VET_VERSION >= 4  # fix 10 raised it to 5 (tests/integration/test_prodfix_fix10.py)
