"""Names a production fix may not use: files that would shadow a module.

Python puts the directory of the file it runs, the test's own directory
(pytest's rootdir / "prepend" import mode) and the repository root on
`sys.path` ahead of site-packages. A file named after an importable module
therefore REPLACES it for every import in that process:

  - `tests/pytest.py` makes `python -m pytest` import the repo's file: it can
    print whatever it likes and exit 0, so a "regression test" fakes "fails
    before, passes after", and after a merge every CI `python -m pytest`
    passes without running a single test;
  - `json.py`, `decimal.py`, `requests.py` ... swap a library under the code
    the proof is meant to exercise;
  - `conftest.py`, `sitecustomize.py`, `usercustomize.py`, `*.pth` run code
    at start-up; `setup.py`, `manage.py`, `settings.py`, `__init__.py`
    change packaging, the framework or a package's import behaviour.

shadowing_problem() refuses all of these by the module name of the FILE
(its stem), for test paths and fix paths alike: the standard library
(`sys.stdlib_module_names`), every top-level package installed in Ido's own
environment (the proof runs with it), and the fixed list above.

regression_test_path_problem() also requires the conventional test naming, under a
tests directory:

    python      <...>/tests|test|__tests__/<...>/test_*.py or *_test.py
    javascript  <...>/tests|test|__tests__/<...>/*.test.js|.mjs|.cjs|.ts
"""

from __future__ import annotations

import sys
from functools import lru_cache
from importlib import metadata
from pathlib import PurePosixPath

from ido.fixes.paths import repo_path_problem

# never a test or a fix file name (stems), whatever is installed
SHADOW_STEMS = frozenset(
    {
        "pytest",
        "_pytest",
        "py",
        "test",
        "tests",
        "conftest",
        "sitecustomize",
        "usercustomize",
        "setup",
        "manage",
        "settings",
        "__init__",
        "__main__",
        "unittest",
        "nose",
        "pluggy",
        "coverage",
    }
)
TEST_DIRS = frozenset({"tests", "test", "__tests__"})
PY_TEST_SUFFIX = ".py"
JS_TEST_SUFFIXES = (".test.js", ".test.mjs", ".test.cjs", ".test.ts")


@lru_cache(maxsize=1)
def installed_top_level() -> frozenset[str]:
    """Top-level import names of every distribution in this environment."""
    try:
        names = set(metadata.packages_distributions())
    except Exception:  # noqa: BLE001 - a broken install leaves the static lists
        names = set()
    return frozenset(n.lower() for n in names if n)


def shadowing_names() -> frozenset[str]:
    stdlib = {n.lower() for n in sys.stdlib_module_names}
    return frozenset(stdlib | installed_top_level() | SHADOW_STEMS)


def _module_stem(name: str) -> str:
    """`pkg.cpython-312-x86_64-linux-gnu.so` -> `pkg`, `json.py` -> `json`."""
    return name.split(".", 1)[0].lower()


def shadowing_problem(path: str) -> str | None:
    """Why the file at `path` could shadow a module or hook start-up, or None."""
    name = PurePosixPath(path).name
    low = name.lower()
    if low.endswith(".pth"):
        return f"{path} is a .pth file (runs code when Python starts)"
    if not low.endswith((".py", ".pyc", ".pyi", ".pyw", ".so", ".pyd")):
        return None
    stem = _module_stem(name)
    if stem in SHADOW_STEMS:
        return f"{path} is named like a start-up, packaging or test-runner module ({stem})"
    if stem in shadowing_names():
        return f"{path} would shadow the installed or standard module {stem!r}"
    return None


def regression_test_path_problem(path: str) -> str | None:
    """Why `path` is not an acceptable NEW regression test file, or None."""
    if repo_path_problem(path):
        return "the test path is not a plain relative path"
    shadow = shadowing_problem(path)
    if shadow:
        return shadow
    p = PurePosixPath(path)
    dirs = [d.lower() for d in p.parts[:-1]]
    name = p.name
    low = name.lower()
    if low.endswith(PY_TEST_SUFFIX):
        stem = low[: -len(PY_TEST_SUFFIX)]
        if not (stem.startswith("test_") or stem.endswith("_test")) or "." in stem:
            return "a python test file must be named test_*.py or *_test.py"
    elif low.endswith(JS_TEST_SUFFIXES):
        if low.count(".") != 2:
            return "a javascript test file must be named <name>.test.js (or .mjs, .cjs, .ts)"
    else:
        return "the test must be a python (test_*.py) or javascript (*.test.js) file"
    if not any(d in TEST_DIRS for d in dirs):
        return "the test must be under a tests directory (tests/, test/ or __tests__/)"
    return None
