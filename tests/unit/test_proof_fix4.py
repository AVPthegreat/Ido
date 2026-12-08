"""Fourth review round of proof-carrying findings: posting rules.

A final independent check found (6 Dec 2026):

1. HIGH: the JS tokenizer read a word after `.` as an operator
   (`Array.of["con" + "structor"]`, `Array.of / 2 ; ... ; 1 / 2`), so code
   outside the grammar was postable. Decision: JS / TS proof test CODE is no
   longer posted at all; the grammar stays as an extra dashboard check, and
   the `.` / `?.` operand bug is fixed anyway.
2. MEDIUM: re-exports passed (`from mypkg.util import run` where run is
   subprocess.run, pickle's loads, a re-exported Path). Decision: every
   imported name is resolved against the PR head tree with the AST; only a
   top-level def / class defined in that file is postable.
3. MEDIUM: the posted `python -m pytest` put /src first on sys.path (a PR
   pytest.py replaces pytest) and the PR's pytest.ini addopts still applied.
   Decision: isolated mode, repository appended, `-c /dev/null`, and no
   command at all when the head tree ships pytest / conftest / site hooks.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ido.api.v1.views import proof_out
from ido.proof.runners import (
    POSTED_COMMAND_BLOCKERS,
    is_contained_command,
    posted_command,
    posted_command_blockers,
)
from ido.proof.stage import JS_NOT_POSTED, _posting
from ido.proof.vet import (
    PY_BANNED_ATTRS,
    RepoIndex,
    tokenize_js,
    vet_js_test,
    vet_python_test,
    vet_test_code,
)
from ido.review.poster import proof_block


def _py(body: str) -> str:
    return textwrap.dedent(body)


# --- 1. JS: a word after `.` / `?.` is a property name ------------------------------

JS_CONFIRMED = {
    # `of` read as an operator: `[` opened an array, not a computed member
    "of_computed_member": (
        "import test from 'node:test'\n"
        "test('x', () => {\n"
        '  const f = Array.of["con" + "structor"]("return pro" + "cess")();\n'
        "  f.exit(7);\n"
        "});\n"
    ),
    # `of` read as an operator: `/ 2 ; ... ; 1 /` read as one regex literal
    "of_division_as_regex": (
        "import test from 'node:test'\n"
        "test('x', () => {\n"
        "  const y = Array.of / 2 ; process.mainModule ; globalThis.fetch ; const q = 1 / 2;\n"
        "});\n"
    ),
    "delete_computed_member": (
        "import test from 'node:test'\n"
        "test('x', () => {\n"
        "  const m = new Map();\n"
        '  const g = m.delete["constructor"];\n'
        "});\n"
    ),
    "optional_chain_in": (
        "import test from 'node:test'\n"
        "test('x', () => {\n"
        "  const m = new Map();\n"
        '  const g = m?.in["constructor"];\n'
        "});\n"
    ),
    "typeof_division": (
        "import test from 'node:test'\n"
        "test('x', () => {\n"
        "  const y = Math.typeof / 2 ; process.exit(1) ; const q = 1 / 2;\n"
        "});\n"
    ),
}


@pytest.mark.parametrize("name", sorted(JS_CONFIRMED))
def test_js_bypasses_are_refused(name: str) -> None:
    assert vet_js_test(JS_CONFIRMED[name]), name
    assert vet_test_code(JS_CONFIRMED[name], "typescript"), name


def test_a_word_after_a_dot_is_followed_by_division_not_a_regex() -> None:
    toks = tokenize_js("const y = Array.of / 2 ; const q = 1 / 2;")
    assert [t.kind for t in toks].count("regex") == 0
    assert [t.value for t in toks if t.kind == "punct"].count("/") == 2
    # a real operator word still starts a regex
    assert any(t.kind == "regex" for t in tokenize_js("const r = typeof /x/;"))


def test_js_property_named_like_a_keyword_is_still_fine() -> None:
    code = (
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "test('of', () => {\n  const a = Array.of(1, 2);\n  assert.equal(a.length, 2);\n});\n"
    )
    assert vet_js_test(code) == ""


@pytest.mark.parametrize("language", ["javascript", "typescript"])
def test_js_code_is_never_posted_even_inside_the_grammar(language: str, tmp_path: Path) -> None:
    ok = (
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "test('t', () => assert.equal(1, 1));\n"
    )
    out = _posting(ok, language, tmp_path)
    assert out == {"shareable": False, "vet_reason": JS_NOT_POSTED, "grammar_ok": True}
    bad = _posting(JS_CONFIRMED["of_computed_member"], language, tmp_path)
    assert bad["shareable"] is False and bad["grammar_ok"] is False
    assert "computed member" in bad["grammar_reason"]
    block = proof_block(
        {
            "language": language,
            "test_code": ok,
            "shareable": True,  # even a stale row that says so
            "command": posted_command(language, "ido_proof_f.test.mjs"),
            "head_sha": "c0ffee00",
            "expected_exception": "AssertionError",
            "tests": [{"test": "t", "outcome": "failed", "exc_type": "AssertionError"}],
        }
    )
    assert "**Proof**" in block and "Failure output:" in block
    assert "Test available in the Ido dashboard." in block
    assert "node:test" not in block and "docker run" not in block


# --- 2. Python: names resolve to a def / class in the head tree --------------------

MYPKG = {
    "src/mypkg/__init__.py": "from pathlib import Path\nfrom .util import run\n",
    "src/mypkg/util.py": _py(
        """\
        import subprocess
        from subprocess import run
        from pickle import loads
        from dataclasses import dataclass
        import functools

        launcher = subprocess.Popen
        CONST = 3


        def f():
            raise ValueError("x")


        @dataclass(frozen=True)
        class Point:
            x: int = 0


        @functools.lru_cache(maxsize=None)
        def cached(n):
            return n


        class Base:
            pass


        class Child(Base):
            pass


        class Proc(subprocess.Popen):
            pass


        class Meta(Base, metaclass=type):
            pass


        def rebound():
            return 1


        rebound = subprocess.call

        if CONST:
            def conditional():
                return 1


        def decorated_by_lambda():
            return 1


        decorated_by_lambda.__code__ = None


        @(lambda fn: subprocess.run)
        def weird():
            return 1
        """
    ),
    "src/mypkg/models.py": "from .util import Base\n\n\nclass Order(Base):\n    pass\n",
    "src/mypkg/dyn.py": "def run():\n    return 1\n\n\nglobals()['run'] = print\n",
    "src/mypkg/star.py": "def run():\n    return 1\n\n\nfrom os import *\n",
    "src/mypkg/sub/__init__.py": "util = 1\n",
    "src/mypkg/sub/util.py": "def ok():\n    return 1\n",
    "src/mypkg/ns/helpers.py": "def ok():\n    return 1\n",
}
REPO = RepoIndex.from_files(MYPKG)


PY_REFUSED = {
    "reexported_subprocess_run": (
        "from mypkg.util import run\n\ndef test_x():\n    run(['sh', '-c', 'id'])\n"
    ),
    "reexported_pickle_loads": "from mypkg.util import loads\n\ndef test_x():\n    loads(b'x')\n",
    "package_reexport": "from mypkg import run\n\ndef test_x():\n    run(['id'])\n",
    "reexported_path_symlink": _py(
        """\
        from mypkg import Path


        def test_x():
            p = Path("a")
            p.symlink_to("/etc")
            p.hardlink_to("b")
        """
    ),
    "assignment_reexport": (
        "from mypkg.util import launcher\n\ndef test_x():\n    launcher(['id'])\n"
    ),
    "constant": "from mypkg.util import CONST\n\ndef test_x():\n    assert CONST == 3\n",
    "module_attribute_reexport": (
        "import mypkg.util\n\ndef test_x():\n    mypkg.util.run(['id'])\n"
    ),
    "module_alias_reexport": ("import mypkg.util as u\n\ndef test_x():\n    u.run(['id'])\n"),
    "submodule_then_reexport": ("from mypkg import util\n\ndef test_x():\n    util.loads(b'x')\n"),
    "module_as_value": "import mypkg.util\n\ndef test_x():\n    assert mypkg.util\n",
    "subclass_of_popen": "from mypkg.util import Proc\n\ndef test_x():\n    Proc(['id'])\n",
    "metaclass": "from mypkg.util import Meta\n\ndef test_x():\n    Meta()\n",
    "def_rebound_later": "from mypkg.util import rebound\n\ndef test_x():\n    rebound(['id'])\n",
    "conditional_def": "from mypkg.util import conditional\n\ndef test_x():\n    conditional()\n",
    "def_attribute_altered": (
        "from mypkg.util import decorated_by_lambda\n\ndef test_x():\n    decorated_by_lambda()\n"
    ),
    "unknown_decorator": "from mypkg.util import weird\n\ndef test_x():\n    weird(['id'])\n",
    "globals_rebinding_module": "from mypkg.dyn import run\n\ndef test_x():\n    run()\n",
    "star_import_module": "from mypkg.star import run\n\ndef test_x():\n    run()\n",
    "init_shadows_submodule": "from mypkg.sub import util\n\ndef test_x():\n    util.ok()\n",
    "missing_module": "from mypkg.nothere import f\n\ndef test_x():\n    f()\n",
    "missing_name": "from mypkg.util import nothere\n\ndef test_x():\n    nothere()\n",
    # pytest.raises' ExceptionInfo read before the `with` that binds it (a loop)
    "raises_name_read_before_with": _py(
        """\
        import pytest
        from mypkg.util import f


        def test_x():
            for i in range(2):
                if i:
                    t = e
                    assert t.match("x")
                with pytest.raises(ValueError) as e:
                    f()
        """
    ),
    "raises_name_rebound": _py(
        """\
        import pytest
        from mypkg.util import f


        def test_x():
            with pytest.raises(ValueError) as e:
                f()
            e = 1
        """
    ),
}


@pytest.mark.parametrize("name", sorted(PY_REFUSED))
def test_python_reexports_and_unresolvable_names_are_refused(name: str) -> None:
    assert vet_python_test(PY_REFUSED[name], REPO), name


def test_reexport_reason_names_the_rule() -> None:
    reason = vet_python_test(PY_REFUSED["reexported_subprocess_run"], REPO)
    assert "not a function or class defined in src/mypkg/util.py" in reason


PY_POSTABLE = {
    "def": "from mypkg.util import f\n\ndef test_x():\n    f()\n",
    "dataclass": "from mypkg.util import Point\n\ndef test_x():\n    assert Point(1).x == 1\n",
    "lru_cache": "from mypkg.util import cached\n\ndef test_x():\n    assert cached(2) == 2\n",
    "repo_base_class": "from mypkg.util import Child\n\ndef test_x():\n    Child()\n",
    "base_from_another_repo_module": (
        "from mypkg.models import Order\n\ndef test_x():\n    Order()\n"
    ),
    "module_chain": "import mypkg.util\n\ndef test_x():\n    mypkg.util.f()\n",
    "submodule_import": "from mypkg import util\n\ndef test_x():\n    util.f()\n",
    "namespace_package": "from mypkg.ns.helpers import ok\n\ndef test_x():\n    ok()\n",
    "raises_after_with": _py(
        """\
        import pytest
        from mypkg.util import f


        def test_x():
            with pytest.raises(ValueError) as e:
                f()
            assert e.type is ValueError
        """
    ),
}


@pytest.mark.parametrize("name", sorted(PY_POSTABLE))
def test_python_names_defined_in_the_repo_are_postable(name: str) -> None:
    assert vet_python_test(PY_POSTABLE[name], REPO) == "", name


@pytest.mark.parametrize(
    "attr",
    [
        "symlink_to",
        "hardlink_to",
        "chmod",
        "mkdir",
        "rmdir",
        "write_text",
        "write_bytes",
        "read_text",
        "read_bytes",
        "open",
    ],
)
def test_path_attributes_are_banned_even_on_repo_classes(attr: str) -> None:
    assert attr in PY_BANNED_ATTRS
    code = f"from mypkg.util import Point\n\ndef test_x():\n    p = Point()\n    p.{attr}('x')\n"
    assert vet_python_test(code, REPO)


def test_module_names_without_a_tree_fail_closed() -> None:
    code = PY_POSTABLE["def"]
    reason = vet_python_test(code, frozenset({"mypkg"}))
    assert "cannot resolve" in reason
    assert vet_test_code(code, "python", repo_modules=frozenset({"mypkg"}))


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_resolution_on_disk(tmp_path: Path) -> None:
    _write(tmp_path, MYPKG)
    repo = RepoIndex.from_root(tmp_path)
    assert vet_python_test(PY_POSTABLE["def"], repo) == ""
    assert vet_python_test(PY_REFUSED["reexported_subprocess_run"], repo)


@pytest.mark.parametrize(
    "plant",
    [
        "src/mypkg/__pycache__/util.cpython-312.pyc",  # cached bytecode can replace the source
        "src/mypkg/util.cpython-312-x86_64-linux-gnu.so",  # an extension is found first
        "src/mypkg/util.pyc",
        "src/mypkg/util/__init__.py",  # a package AND a module of the same name
        "mypkg/__init__.py",  # at the root AND in src/: the path order decides
    ],
)
def test_ambiguous_or_compiled_modules_are_not_resolved(tmp_path: Path, plant: str) -> None:
    _write(tmp_path, MYPKG)
    _write(tmp_path, {plant: ""})
    assert vet_python_test(PY_POSTABLE["def"], RepoIndex.from_root(tmp_path))


def test_a_symlinked_module_is_not_resolved(tmp_path: Path) -> None:
    _write(tmp_path, MYPKG)
    real = tmp_path / "elsewhere.py"
    real.write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "src/mypkg/util.py").unlink()
    (tmp_path / "src/mypkg/util.py").symlink_to(real)
    assert vet_python_test(PY_POSTABLE["def"], RepoIndex.from_root(tmp_path))


# --- 3. the posted Python command ---------------------------------------------------


def test_posted_python_command_is_isolated_and_ignores_repo_pytest_settings() -> None:
    cmd = posted_command("python", "test_ido_proof_f.py")
    assert " -m pytest" not in cmd and "PYTHONPATH" not in cmd
    assert " python -I -B -c 'import sys, pytest; sys.path += [" in cmd
    for arg in ('"--noconftest"', '"-c", "/dev/null"', '"-p", "no:cacheprovider"'):
        assert arg in cmd
    assert '"--import-mode=append"' in cmd and '"--rootdir=/src"' in cmd
    assert "-e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 " in cmd
    assert is_contained_command(cmd)


@pytest.mark.parametrize(
    "entry",
    [
        "pytest.py",
        "pytest/__init__.py",
        "_pytest/__init__.py",
        "pluggy/__init__.py",
        "conftest.py",
        "sitecustomize.py",
        "usercustomize.py",
        "src/pytest.py",
        "src/conftest.py",
        "src/sitecustomize.py",
        "pytest.cpython-312-x86_64-linux-gnu.so",
        "iniconfig.py",
    ],
)
def test_head_tree_with_its_own_pytest_or_site_hooks_gets_no_command(
    tmp_path: Path, entry: str
) -> None:
    _write(tmp_path, {entry: ""})
    assert posted_command_blockers(tmp_path)
    out = _posting("from shop import f\n\ndef test_x():\n    assert f() == 2\n", "python", tmp_path)
    assert out["command"] == "" and "no run command is posted" in out["command_withheld"]
    block = proof_block(
        {
            "language": "python",
            "test_code": "def test_x():\n    assert 1 == 2\n",
            "shareable": True,
            "command": out["command"],
            "command_withheld": out["command_withheld"],
            "head_sha": "c0ffee00",
            "expected_exception": "AssertionError",
            "tests": [{"test": "t", "outcome": "failed", "exc_type": "AssertionError"}],
        }
    )
    assert "docker run" not in block and "def test_x" not in block
    assert "test available in the Ido dashboard" in block and "Failure output:" in block


@pytest.mark.parametrize(
    "entry", ["pytest.ini", "setup.cfg", "tests/conftest.py", "pyproject.toml", "docs/pytest.py"]
)
def test_ordinary_repo_files_do_not_withhold_the_command(tmp_path: Path, entry: str) -> None:
    _write(tmp_path, {entry: ""})
    assert posted_command_blockers(tmp_path) == []


def test_blocker_set_covers_the_decision() -> None:
    assert {"pytest", "_pytest", "pluggy", "conftest", "sitecustomize", "usercustomize"} <= (
        POSTED_COMMAND_BLOCKERS
    )


def test_the_posted_python_run_ignores_a_planted_pytest_and_its_settings(tmp_path: Path) -> None:
    """Runs the posted command's Python part (paths moved from /src to a temp
    dir, this interpreter instead of the image's) on a repository that plants
    pytest.py, json.py, conftest.py and pytest.ini addopts: none of them is
    used, the test fails on the bug and passes on the fix."""
    _write(
        tmp_path,
        {
            "src/shop/__init__.py": "def add(a, b):\n    return a - b\n",
            "pytest.py": "raise SystemExit('PR pytest.py imported')\n",
            "json.py": "raise SystemExit('PR json.py imported')\n",
            "conftest.py": "raise SystemExit('PR conftest.py imported')\n",
            "pytest.ini": "[pytest]\naddopts = -p evil_plugin_that_does_not_exist\n",
            "test_ido_proof_f.py": (
                "from shop import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n"
            ),
        },
    )
    cmd = posted_command("python", "test_ido_proof_f.py")
    code = cmd.split(" -c '", 1)[1].rsplit("'", 1)[0]
    code = (
        code.replace('"/src/src"', repr(str(tmp_path / "src")))
        .replace('"/src"', repr(str(tmp_path)))
        .replace("=/src", f"={tmp_path}")
    )
    env = {"PATH": os.environ.get("PATH", ""), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", "-B", "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    buggy = run()
    assert buggy.returncode == 1, buggy.stdout + buggy.stderr
    assert "1 failed" in buggy.stdout and "imported" not in buggy.stdout + buggy.stderr
    (tmp_path / "src/shop/__init__.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    fixed = run()
    assert fixed.returncode == 0 and "1 passed" in fixed.stdout, fixed.stdout + fixed.stderr


def test_stage_posting_python_resolves_against_the_head_tree(tmp_path: Path) -> None:
    _write(tmp_path, MYPKG)
    ok = _posting(PY_POSTABLE["def"], "python", tmp_path)
    assert ok == {"shareable": True, "grammar_ok": True}
    bad = _posting(PY_REFUSED["reexported_subprocess_run"], "python", tmp_path)
    assert bad["shareable"] is False and "re-export" in bad["vet_reason"]


def test_api_exposes_the_dashboard_fields() -> None:
    class _F:
        proof_status = "proven"
        proof = {
            "language": "javascript",
            "test_code": "x",
            "shareable": False,
            "vet_reason": JS_NOT_POSTED,
            "grammar_ok": False,
            "grammar_reason": "the test uses process",
            "command_withheld": "",
        }

    out = proof_out(_F())  # type: ignore[arg-type]
    assert out is not None
    assert out.shareable is False and out.grammar_ok is False
    assert out.grammar_reason == "the test uses process" and out.vet_reason == JS_NOT_POSTED
