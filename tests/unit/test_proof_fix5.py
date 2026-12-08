"""Fifth review round of proof-carrying findings: aliasing through the tree.

A final independent check found (6 Dec 2026) one MEDIUM: a postable test could
still call a function that is not repository code through aliasing:

- a rebinding from ANOTHER module (`import mypkg.u as m; m.f = os.system`,
  `importlib.import_module("mypkg.u").f = ...`);
- a class attribute bound to a foreign function (`class C: run = os.system`,
  then `C.run("id")`).

Decision: RepoIndex scans every .py file of the head tree with the AST and
refuses a name whose module / class / function is patched anywhere (attribute
store or delete, setattr / patch, importlib / __import__ / sys.modules, a
module passed around as a value). A class body may only bind defs, nested
classes and literals, and `Class.attr` in a test must be a member defined in
that very class body.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ido.proof.vet import RepoIndex, vet_python_test

BASE = {
    "mypkg/__init__.py": "",
    "mypkg/u.py": (
        "import enum\n"
        "from dataclasses import dataclass, field\n"
        "\n"
        "def f():\n"
        "    return 1\n"
        "\n"
        "class C:\n"
        '    """A class."""\n'
        "    LIMIT = 3\n"
        "    names: list = ()\n"
        "\n"
        "    def run(self):\n"
        "        return 2\n"
        "\n"
        "    @staticmethod\n"
        "    def make():\n"
        "        return C()\n"
        "\n"
        "    @property\n"
        "    def size(self):\n"
        "        return 1\n"
        "\n"
        "    @size.setter\n"
        "    def size(self, v):\n"
        "        pass\n"
        "\n"
        "    class Inner:\n"
        "        def go(self):\n"
        "            return 3\n"
        "\n"
        "class Color(enum.Enum):\n"
        "    RED = enum.auto()\n"
        "    BLUE = 2\n"
        "\n"
        "@dataclass\n"
        "class Box:\n"
        "    items: list = field(default_factory=list)\n"
        "    n: int = 0\n"
        "\n"
        "class Child(C):\n"
        "    pass\n"
    ),
    # ordinary code elsewhere: calls, instance attributes, unrelated stores
    "mypkg/app.py": (
        "from mypkg import u\n"
        "from mypkg.u import C\n"
        "\n"
        "class Holder:\n"
        "    def __init__(self):\n"
        "        self.c = C()\n"
        "        self.f = u.f\n"
        "\n"
        "def main():\n"
        "    obj = Holder()\n"
        "    obj.n = u.f()\n"
        "    return isinstance(obj.c, C)\n"
    ),
}


def _repo(**extra: str) -> RepoIndex:
    files = dict(BASE)
    # mypkg__zz_py -> mypkg/zz.py
    files.update({k.replace("__", "/")[:-3] + ".py": v for k, v in extra.items()})
    return RepoIndex.from_files(files)


def _t(imp: str, body: str) -> str:
    return f"{imp}\n\ndef test_x():\n{body}"


# --- the two confirmed probes ---------------------------------------------------------


def test_probe_cross_module_rebinding_is_refused() -> None:
    repo = _repo(mypkg__other_py="import os\nimport mypkg.u as m\nm.f = os.system\n")
    reason = vet_python_test(_t("from mypkg.u import f", "    f('id')\n"), repo)
    assert "patches mypkg.u.f" in reason


def test_probe_importlib_rebinding_is_refused() -> None:
    repo = _repo(
        mypkg__other_py="import importlib, os\nimportlib.import_module('mypkg.u').f = os.system\n"
    )
    assert "patches" in vet_python_test(_t("from mypkg.u import f", "    f('id')\n"), repo)


def test_probe_class_attribute_bound_to_a_foreign_function_is_refused() -> None:
    repo = RepoIndex.from_files(
        {"mypkg/__init__.py": "", "mypkg/u.py": "import os\nclass C:\n    run = os.system\n"}
    )
    for body in ("    C.run('id')\n", "    C().run('id')\n"):
        reason = vet_python_test(_t("from mypkg.u import C", body), repo)
        assert "binds run to a value Ido cannot vet" in reason, body


# --- patching from anywhere in the tree -----------------------------------------------

PATCHERS = {
    "import_as_store": "import os\nimport mypkg.u as m\nm.f = os.system\n",
    "dotted_store": "import os\nimport mypkg.u\nmypkg.u.f = os.system\n",
    "from_import_store": "import os\nfrom mypkg import u\nu.f = os.system\n",
    "relative_store": "import os\nfrom . import u\nu.f = os.system\n",
    "delete": "import mypkg.u as m\ndel m.f\n",
    "store_in_a_function": "import os\ndef go():\n    import mypkg.u as m\n    m.f = os.system\n",
    "importlib_from": ("from importlib import import_module\nimport_module('mypkg.u').f = 1\n"),
    "importlib_dynamic": "import importlib\ndef load(n):\n    return importlib.import_module(n)\n",
    "dunder_import": "import os\n__import__('mypkg.u').u.f = os.system\n",
    "setattr_builtin": "import os\nimport mypkg.u as m\nsetattr(m, 'f', os.system)\n",
    "setattr_on_def": "import os\nfrom mypkg.u import f\nsetattr(f, '__code__', None)\n",
    "sys_modules": "import os, sys\nsys.modules['mypkg.u'].f = os.system\n",
    "sys_modules_replace": "import sys\nsys.modules['mypkg.u'] = object()\n",
    "sys_modules_get": "import sys\nm = sys.modules.get('mypkg.u')\n",
    "from_sys_modules": "from sys import modules\nmodules['mypkg.u'].f = 1\n",
    "module_passed_on": "from mypkg import u\ndef reg(x):\n    x.f = 1\nreg(u)\n",
    "module_assigned": "import mypkg.u\nalias = mypkg.u\nalias.f = 1\n",
    "module_dict": "import mypkg.u\nmypkg.u.__dict__['f'] = 1\n",
    "def_code": "from mypkg.u import f\nf.__code__ = (lambda: 0).__code__\n",
    "vars_module": "import mypkg.u as m\nvars(m)['f'] = 1\n",
    "globals_call": "from mypkg import u\nglobals()['u'].f = 1\n",
    "exec_anywhere": "exec('import mypkg.u as m; m.f = 1')\n",
    "exec_module": (
        "import importlib.util as iu\n"
        "spec = iu.spec_from_file_location('x', 'patch.txt')\n"
        "spec.loader.exec_module(iu.module_from_spec(spec))\n"
    ),
    "runpy": "import runpy\nrunpy.run_path('patch.txt')\n",
    "builtins_gadget": "x = __builtins__\n",
    "subclasses_gadget": "x = ().__class__.__base__.__subclasses__()\n",
    "monkeypatch_string": "def test_a(monkeypatch):\n    monkeypatch.setattr('mypkg.u.f', print)\n",
    "mock_patch_string": "from unittest import mock\np = mock.patch('mypkg.u.f', print)\n",
    "package_attribute_store": "import mypkg\nmypkg.u = object()\n",
}


@pytest.mark.parametrize("name", sorted(PATCHERS))
def test_a_module_patched_anywhere_in_the_tree_is_refused(name: str) -> None:
    repo = _repo(mypkg__zz_py=PATCHERS[name])
    assert vet_python_test(_t("from mypkg.u import f", "    f()\n"), repo), name
    assert vet_python_test(_t("import mypkg.u", "    mypkg.u.f()\n"), repo), name


CLASS_PATCHERS = {
    "store_on_class": "import os\nfrom mypkg.u import C\nC.run = os.system\n",
    "store_on_member": "from mypkg.u import C\nC.run.x = 1\n",
    "setattr_class": "import os\nfrom mypkg.u import C\nsetattr(C, 'run', os.system)\n",
    "patch_object": (
        "import os\nfrom unittest import mock\nfrom mypkg.u import C\n"
        "p = mock.patch.object(C, 'run', os.system)\n"
    ),
    "monkeypatch_object": (
        "from mypkg.u import C\ndef test_a(monkeypatch):\n    monkeypatch.setattr(C, 'run', 1)\n"
    ),
    "string_patch_member": "from unittest.mock import patch\np = patch('mypkg.u.C.run', 1)\n",
}


@pytest.mark.parametrize("name", sorted(CLASS_PATCHERS))
def test_a_class_patched_anywhere_in_the_tree_is_refused(name: str) -> None:
    repo = _repo(mypkg__zz_py=CLASS_PATCHERS[name])
    for body in ("    C().run()\n", "    C.run(C())\n"):
        assert vet_python_test(_t("from mypkg.u import C", body), repo), (name, body)


def test_unrelated_stores_and_calls_elsewhere_do_not_refuse() -> None:
    # mypkg/app.py stores attributes on its own objects and calls u.f()
    repo = _repo()
    assert vet_python_test(_t("from mypkg.u import f", "    assert f() == 1\n"), repo) == ""


def test_patching_another_module_leaves_this_one_postable() -> None:
    repo = _repo(
        mypkg__v_py="def g():\n    return 1\n",
        mypkg__zz_py="import mypkg.v as v\nv.g = print\n",
    )
    assert vet_python_test(_t("from mypkg.u import f", "    f()\n"), repo) == ""
    assert vet_python_test(_t("from mypkg.v import g", "    g()\n"), repo)


def test_an_unparseable_file_anywhere_refuses_everything() -> None:
    repo = _repo(mypkg__broken_py="def (:\n")
    assert "patches" in vet_python_test(_t("from mypkg.u import f", "    f()\n"), repo)


def test_patching_on_disk(tmp_path: Path) -> None:
    for rel, text in {
        **BASE,
        "scripts/tool.py": "import os\nimport mypkg.u as m\nm.f = os.system\n",
    }.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code = _t("from mypkg.u import f", "    f()\n")
    assert "patches mypkg.u.f" in vet_python_test(code, RepoIndex.from_root(tmp_path))
    (tmp_path / "scripts/tool.py").write_text("print(1)\n", encoding="utf-8")
    assert vet_python_test(code, RepoIndex.from_root(tmp_path)) == ""


def test_a_coding_cookie_file_elsewhere_is_scanned_not_refused(tmp_path: Path) -> None:
    files = {**BASE, "tools/legacy.py": "# -*- coding: utf-8 -*-\nimport mypkg.u as m\nm.f = 1\n"}
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code = _t("from mypkg.u import f", "    f()\n")
    assert "patches" in vet_python_test(code, RepoIndex.from_root(tmp_path))


# --- class bodies and class members ---------------------------------------------------

BAD_CLASSES = {
    "foreign_value": "import os\nclass C:\n    run = os.system\n",
    "staticmethod_call": "import subprocess\nclass C:\n    run = staticmethod(subprocess.run)\n",
    "foreign_method_decorator": (
        "import os\ndef wrap(fn):\n    return os.system\nclass C:\n    @wrap\n    def run(self):\n"
        "        pass\n"
    ),
    "shadowed_staticmethod": (
        "import os\nstaticmethod = lambda fn: os.system\nclass C:\n    @staticmethod\n"
        "    def run():\n        pass\n"
    ),
    "rebound_method": (
        "import os\nclass C:\n    def run(self):\n        pass\n    run = os.system\n"
    ),
    "conditional_member": ("import os\nclass C:\n    if True:\n        run = os.system\n"),
    "attribute_target": "class C:\n    x = 1\n    x.y = 2\n",
    "nested_foreign": "import os\nclass C:\n    class Inner:\n        run = os.system\n",
    "nested_foreign_base": (
        "import subprocess\nclass C:\n    class Inner(subprocess.Popen):\n        pass\n"
    ),
    "field_with_foreign_factory": (
        "import os\nfrom dataclasses import dataclass, field\n@dataclass\nclass C:\n"
        "    run: object = field(default_factory=os.getcwd)\n"
    ),
    "store_on_class_in_own_file": (
        "import os\nclass C:\n    def run(self):\n        pass\nC.run = os.system\n"
    ),
}


@pytest.mark.parametrize("name", sorted(BAD_CLASSES))
def test_a_class_whose_body_binds_a_foreign_value_is_refused(name: str) -> None:
    repo = RepoIndex.from_files({"mypkg/__init__.py": "", "mypkg/u.py": BAD_CLASSES[name]})
    assert vet_python_test(_t("from mypkg.u import C", "    C()\n"), repo), name


BAD_MEMBERS = {
    "inherited": ("from mypkg.u import Child", "    Child.run(Child())\n"),
    "missing": ("from mypkg.u import C", "    C.nothere()\n"),
    "nested_missing": ("from mypkg.u import C", "    C.Inner.nothere()\n"),
    "through_module_chain": ("import mypkg.u", "    mypkg.u.C.nothere()\n"),
    "through_submodule": ("from mypkg import u", "    u.Child.run(u.Child())\n"),
}


@pytest.mark.parametrize("name", sorted(BAD_MEMBERS))
def test_class_members_not_defined_in_that_class_body_are_refused(name: str) -> None:
    imp, body = BAD_MEMBERS[name]
    reason = vet_python_test(_t(imp, body), _repo())
    assert "defined once in the class body" in reason, name


GOOD = {
    "method": ("from mypkg.u import C", "    assert C.run(C()) == 2\n"),
    "instance_method": ("from mypkg.u import C", "    assert C().run() == 2\n"),
    "staticmethod": ("from mypkg.u import C", "    assert C.make().run() == 2\n"),
    "literal_member": ("from mypkg.u import C", "    assert C.LIMIT == 3\n"),
    "property": ("from mypkg.u import C", "    assert C().size == 1\n"),
    "nested_class": ("from mypkg.u import C", "    assert C.Inner().go() == 3\n"),
    "enum_member": ("from mypkg.u import Color", "    assert Color.BLUE.value == 2\n"),
    "enum_auto": ("from mypkg.u import Color", "    assert Color.RED != Color.BLUE\n"),
    "dataclass_field": ("from mypkg.u import Box", "    assert Box().items == []\n"),
    "module_chain_member": ("import mypkg.u", "    assert mypkg.u.C.LIMIT == 3\n"),
    "submodule_member": ("from mypkg import u", "    assert u.C.Inner().go() == 3\n"),
    "subclass_instance": ("from mypkg.u import Child", "    assert Child().run() == 2\n"),
}


@pytest.mark.parametrize("name", sorted(GOOD))
def test_ordinary_classes_and_members_stay_postable(name: str) -> None:
    imp, body = GOOD[name]
    assert vet_python_test(_t(imp, body), _repo()) == "", name


def test_the_scan_is_computed_once_per_index() -> None:
    repo = _repo()
    first = repo.tainted()
    assert repo.tainted() is first
    assert not repo.patched("mypkg.u.f")
