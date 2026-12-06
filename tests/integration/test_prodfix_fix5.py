"""Regression tests for the fifth review of PR #39 (function-scope gate).

1. MEDIUM: a top-level `setup()` followed by `{ ... }` was read as a method
   body. A method header now opens a function only directly inside a
   class body or an object literal.
2. MEDIUM: inside a function, stores / deletes on non-local objects,
   `global` / `nonlocal`, and functions that run at import time (called at
   module level, decorators, JS IIFEs) auto-merged. Now PR only.
3. LOW: aliases of dangerous modules, `getattr` on a module, pickle /
   marshal, `open(..., "w")`, `__subclasses__` / `__globals__` /
   `__builtins__` are refused.

Pure functions, no network, no model spend.
"""

from __future__ import annotations

import pytest

from ido.prodfix.scope import js_scope_problems, python_scope_problems, scope_problems


def _py(before: str, after: str) -> list[str]:
    return scope_problems("app/mod.py", before, after)


def _js(before: str, after: str) -> list[str]:
    return scope_problems("web/mod.ts", before, after)


# --- 1. method headers only inside a class body or an object literal ----------------


class TestJsMethodHeader:
    @pytest.mark.parametrize(
        ("before", "after"),
        [
            # ASI: a call statement, then a plain block at top level
            (
                "setup()\n{\n  globalThing.verify = true;\n}\n",
                "setup()\n{\n  globalThing.verify = false;\n}\n",
            ),
            ("init(cfg)\n{\n  y = 1;\n}\n", "init(cfg)\n{\n  y = 2;\n}\n"),
            ("foo(a) {\n  y = 1;\n}\n", "foo(a) {\n  y = 2;\n}\n"),
            # a method-like head inside a plain block is not a method either
            (
                "if (x) {\n  setup()\n  {\n    y = 1;\n  }\n}\n",
                "if (x) {\n  setup()\n  {\n    y = 2;\n  }\n}\n",
            ),
        ],
    )
    def test_top_level_call_then_block_is_refused(self, before: str, after: str) -> None:
        assert js_scope_problems(before, after)

    def test_inside_a_function_a_call_then_block_is_still_inside_the_function(self) -> None:
        before = "function f() {\n  setup()\n  {\n    y = 1;\n  }\n}\n"
        assert js_scope_problems(before, before.replace("y = 1", "y = 2")) == []

    @pytest.mark.parametrize(
        "before",
        [
            "class A {\n  x = 1;\n  m(a, b) {\n    return 1;\n  }\n}\n",
            "export default class A extends B {\n  static async m() {\n    return 1;\n  }\n}\n",
            "const o = {\n  a: 1,\n  m(a, b) {\n    return 1;\n  },\n};\n",
            "const o = {\n  first() {\n    return 0;\n  },\n  m() {\n    return 1;\n  },\n};\n",
            "export default {\n  m() {\n    return 1;\n  },\n};\n",
        ],
    )
    def test_methods_in_classes_and_object_literals_still_auto_merge(self, before: str) -> None:
        assert js_scope_problems(before, before.replace("return 1", "return 2")) == []


# --- 2. Python: what a changed function touches and who runs it ---------------------


class TestPyForeignStores:
    @pytest.mark.parametrize(
        "body",
        [
            "    ssl._create_default_https_context = ssl._create_unverified_context\n",
            "    requests.Session.verify = False\n",
            "    del json.loads\n",
            "    CONFIG['debug'] = True\n",
            "    CONFIG.retries += 1\n",
            "    s = requests.Session\n    s.verify = False\n",
            "    get_client().verify = False\n",
            "    for json.x in [1]:\n        pass\n",
        ],
    )
    def test_stores_on_non_locals_are_refused(self, body: str) -> None:
        before = "import ssl, requests, json\nCONFIG = {}\n\n\ndef setup():\n    pass\n"
        after = before.replace("    pass\n", body)
        problems = _py(before, after)
        assert any("not a local variable" in p for p in problems), problems

    @pytest.mark.parametrize(
        "body",
        [
            "    self.total = 1\n",
            "    cls.count = 1\n",
            "    obj = Thing()\n    obj.verify = False\n",
            "    item.price = 2\n",
            "    out = {}\n    out['a'] = 1\n",
            "    obj = Thing()\n\n    def inner():\n        obj.x = 1\n\n    inner()\n",
        ],
    )
    def test_stores_on_locals_self_and_params_auto_merge(self, body: str) -> None:
        before = "class Thing:\n    def run(self, item, cls=None):\n        pass\n"
        after = before.replace("        pass\n", "    " + body.replace("\n    ", "\n        "))
        assert python_scope_problems(before, after) == []


class TestPyGlobalNonlocal:
    def test_global_in_changed_function_is_refused_even_off_the_changed_line(self) -> None:
        before = "X = 1\n\n\ndef f():\n    global X\n    X = 1\n    return 0\n"
        problems = _py(before, before.replace("return 0", "return 1"))
        assert any("global / nonlocal" in p for p in problems)

    def test_nonlocal_in_nested_function_is_refused(self) -> None:
        before = (
            "def f():\n    n = 0\n\n    def g():\n        nonlocal n\n        n += 1\n"
            "    g()\n    return n\n"
        )
        problems = _py(before, before.replace("return n", "return n + 1"))
        assert any("global / nonlocal" in p for p in problems)


class TestPyImportTime:
    @pytest.mark.parametrize(
        "tail",
        [
            "setup()\n",
            "if __name__ == '__main__':\n    setup()\n",
            "VALUE = setup()\n",
            "atexit.register(setup)\n",
            "def main():\n    setup()\n\n\nmain()\n",  # reached from a module-level call
            "class C:\n    X = setup()\n",  # class bodies run at import
            "def other(x=setup()):\n    return x\n",  # defaults run at import
        ],
    )
    def test_function_called_at_import_is_refused(self, tail: str) -> None:
        before = "import atexit\n\n\ndef setup():\n    return 1\n\n\n" + tail
        problems = _py(before, before.replace("return 1", "return 2", 1))
        assert any("runs at import time" in p for p in problems), problems

    def test_decorator_is_refused(self) -> None:
        before = "def deco(fn):\n    return fn\n\n\n@deco\ndef f():\n    return 1\n"
        problems = _py(before, before.replace("return fn", "return None"))
        assert any("deco()" in p for p in problems)

    def test_decorator_factory_used_in_a_nested_function_is_refused(self) -> None:
        before = (
            "def deco(n):\n    return lambda fn: fn\n\n\n"
            "def outer():\n    @deco(1)\n    def f():\n        return 1\n    return f\n"
        )
        problems = _py(before, before.replace("lambda fn: fn", "lambda fn: None"))
        assert any("deco()" in p for p in problems)

    def test_init_of_class_instantiated_at_import_is_refused(self) -> None:
        before = (
            "class Client:\n    def __init__(self):\n        self.verify = True\n\n\n"
            "CLIENT = Client()\n"
        )
        problems = _py(before, before.replace("= True", "= False"))
        assert any("__init__()" in p for p in problems)

    def test_init_subclass_is_refused(self) -> None:
        before = "class Base:\n    def __init_subclass__(cls):\n        cls.x = 1\n"
        problems = _py(before, before.replace("= 1", "= 2"))
        assert any("__init_subclass__()" in p for p in problems)

    def test_function_only_called_from_other_functions_auto_merges(self) -> None:
        before = (
            "def helper(x):\n    return x\n\n\n"
            "def view(request):\n    return helper(request)\n\n\n"
            "class Cart:\n    def total(self):\n        return helper(1)\n\n\n"
            "@route('/x')\ndef page():\n    return view(None)\n"
        )
        assert python_scope_problems(before, before.replace("return x", "return x + 1")) == []


class TestJsLoadTime:
    @pytest.mark.parametrize(
        "source",
        [
            "(() => {\n  globalConfig.x = 1;\n})();\n",
            "(function () {\n  globalConfig.x = 1;\n})();\n",
            "!function () {\n  globalConfig.x = 1;\n}();\n",
            "(function () {\n  globalConfig.x = 1;\n}).call(this);\n",
            "function setup() {\n  globalConfig.x = 1;\n}\nsetup();\n",
            "const setup = () => {\n  globalConfig.x = 1;\n};\nsetTimeout(setup, 0);\n",
            "function Setup() {\n  globalConfig.x = 1;\n}\nconst s = new Setup();\n",
            "const o = {\n  setup() {\n    globalConfig.x = 1;\n  },\n};\no.setup();\n",
        ],
    )
    def test_function_run_at_top_level_is_refused(self, source: str) -> None:
        problems = _js(source, source.replace("x = 1", "x = 2"))
        assert any("load time" in p for p in problems), problems

    @pytest.mark.parametrize(
        "source",
        [
            "export function setup() {\n  return 1;\n}\n",
            "app.get('/', (req, res) => {\n  return 1;\n});\n",
            "function setup() {\n  return 1;\n}\nmodule.exports = { setup, other };\n",
            "function setup() {\n  return 1;\n}\nfunction main() {\n  setup();\n}\n",
        ],
    )
    def test_function_not_run_at_top_level_auto_merges(self, source: str) -> None:
        assert _js(source, source.replace("return 1", "return 2")) == []


# --- 3. dangerous aliases and constructs --------------------------------------------


class TestPyDangerousAliases:
    @pytest.mark.parametrize(
        ("imports", "body", "label"),
        [
            ("import os", "    o = os\n    o.system('id')\n", "dangerous module"),
            ("import os as o", "    o.system('id')\n", "dangerous module"),
            ("from os import system", "    system('id')\n", "dangerous module"),
            ("import shutil", "    shutil.rmtree('/srv')\n", "shutil"),
            ("import pickle", "    return pickle.loads(b)\n", "pickle"),
            ("import marshal as m", "    return m.loads(b)\n", "dangerous module"),
            ("from pickle import loads", "    return loads(b)\n", "dangerous module"),
            ("import ctypes as c", "    c.CDLL('x')\n", "dangerous module"),
            ("import os", "    getattr(os, 'system')('id')\n", "getattr on a module"),
            ("import json", "    getattr(json, 'loads')\n", "getattr on a module"),
            ("import os", "    os.remove('/etc/x')\n", "os.remove"),
            ("", "    open('/etc/x', 'w').write('y')\n", "write mode"),
            ("", "    open('/etc/x', mode='a+')\n", "write mode"),
            ("", "    open('/etc/x', b)\n", "write mode"),
            ("import pathlib", "    pathlib.Path(b).open('wb')\n", "write mode"),
            ("import pathlib", "    pathlib.Path(b).write_text('x')\n", "write_text"),
            ("", "    return b.__class__.__subclasses__()\n", "__subclasses__"),
            ("", "    return f.__globals__\n", "__globals__"),
            ("", "    return b.__builtins__\n", "__builtins__"),
        ],
    )
    def test_refused(self, imports: str, body: str, label: str) -> None:
        before = f"{imports}\n\n\ndef f(b):\n    return 1\n"
        problems = _py(before, before.replace("    return 1\n", body))
        assert any(label in p for p in problems), problems

    @pytest.mark.parametrize(
        ("imports", "body"),
        [
            ("import os", "    return os.path.join(b, 'x')\n"),
            ("from os import path", "    return path.join(b, 'x')\n"),
            ("import os.path as osp", "    return osp.join(b, 'x')\n"),
            ("", "    return open(b).read()\n"),
            ("", "    return open(b, 'rb').read()\n"),
            ("import json", "    return getattr(b, 'name')\n"),
        ],
    )
    def test_safe_uses_auto_merge(self, imports: str, body: str) -> None:
        before = f"{imports}\n\n\ndef f(b):\n    return 1\n"
        assert _py(before, before.replace("    return 1\n", body)) == []

    def test_pickle_text_refused_in_js_too(self) -> None:
        before = "function f(b) {\n  return 1;\n}\n"
        problems = _js(before, before.replace("return 1", "return pickle.loads(b)"))
        assert any("pickle" in p for p in problems)


class TestPyImportTimeAliases:
    @pytest.mark.parametrize(
        "tail",
        ["handler = setup\nhandler()\n", "HOOKS = {'x': setup}\nHOOKS['x']()\n"],
    )
    def test_alias_or_registry_at_module_level_is_refused(self, tail: str) -> None:
        before = "def setup():\n    return 1\n\n\n" + tail
        problems = _py(before, before.replace("return 1", "return 2"))
        assert any("runs at import time" in p for p in problems), problems
