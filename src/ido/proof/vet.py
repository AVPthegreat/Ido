"""Which proof tests Ido may POST: a small grammar, checked on the parsed test.

A proven finding's test is shown in the PR comment for maintainers to run,
and the model that wrote it read PR content (prompt injection). Two earlier
rounds allowlisted imports and names but kept the full language, and every
round found a new way to evaluate a string (pytest's string skipif / xfail
conditions, `indirect=True` parametrize unlocking real fixtures, quoted
object keys, `str.format` traversal). So a postable test must now fit a
deliberately tiny grammar; anything else is not postable. Two layers, both
required (docs/proof.md):

1. this grammar (what may be shown at all), and
2. the posted command runs the test in a throwaway container with no
   network and a read-only repository mount (ido.proof.runners.posted_command),
   never bare on the maintainer's machine; the comment still says
   "Review the test before running it."

Round 4 (6 Dec 2026): JS / TS test code is never posted (the token grammar
below was escaped through `Array.of[...]`); it is only an extra check for the
dashboard view. A Python test's imported names are resolved against the PR
head tree (RepoIndex): each must be a top-level def / class defined in that
file, not an import or assignment re-export.

python  (ast) top level: a docstring, `import pytest` (no alias), imports from
        the repository's own modules, and zero-argument `def test_*():`
        functions. No decorators, classes, fixtures, async, global /
        nonlocal, lambdas, f-strings, nested functions. Statements in a test:
        assignment to plain names (or a subscript), `+=` and friends,
        expression statements, assert, pass, if / else, for over names, and
        `with pytest.raises(...) [as e]`. `pytest` is usable only as
        `pytest.raises(...)` / `pytest.approx(...)`. A name that is read must
        be a repository import, a local of that test, an allowed builtin
        (len, int, str, ... repr) or a builtin exception class. Attributes
        only on repository names and on local result values (never on a
        literal, a builtin, or `pytest`), never dunders, never names that
        start with "_", and never the file / process / formatting names
        (open, write, format, format_map, touch, rename, replace, unlink,
        system, exec, ...) or frame / traceback introspection (tb_*, f_*,
        gi_*, ...). `with pytest.raises(...) as e`: e is usable only as
        `e.value` / `e.type`.
js / ts (strict tokenizer, then a token grammar) top level: `import { a, b }
        from './relative'`, `import test from 'node:test'` / `import { test,
        it } from 'node:test'`, `import assert from 'node:assert(/strict)'`,
        and `test('name', () => ...)` / `it(...)` calls with a plain
        zero-parameter arrow (optionally async). Inside: `const` / `let name =`,
        calls, member access with `.` (never computed `x[k]`), object
        literals with plain identifier keys, array literals, plain template
        literals. Refused: destructuring, quoted or computed keys, methods /
        getters in literals, arrow parameters, function / class / this /
        import() / require, `${...}` in templates, constructor, prototype,
        Function, any dunder, and every free name that is not imported,
        declared in an enclosing block, or a small set of inert globals
        (Number, Math, JSON, ...).

A refused test is NOT dropped: it still runs in the sandbox (the sandbox is
the security boundary), but its code is never posted; the comment shows the
failure output only and points to the dashboard.

Residual risk (also in docs/proof.md): the repository's own code is
importable, and a module the PR adds may itself do anything when imported
or called. That is what the container in layer 2 is for, and why the
comment still says "Review the test before running it".
"""

from __future__ import annotations

import ast
import builtins
import io
import os
import re
import sys
import time
import tokenize
from dataclasses import dataclass
from pathlib import Path

# --- python ----------------------------------------------------------------------

# builtins a postable test may call or name
PY_ALLOWED_BUILTINS = frozenset(
    {
        "len",
        "int",
        "str",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "sorted",
        "sum",
        "min",
        "max",
        "abs",
        "round",
        "range",
        "isinstance",
        "repr",
    }
)
# builtin exception classes (for pytest.raises(ValueError), isinstance, ...)
PY_EXCEPTION_NAMES = frozenset(
    name
    for name in dir(builtins)
    if isinstance(getattr(builtins, name), type)
    and issubclass(getattr(builtins, name), BaseException)
)
PY_BUILTIN_NAMES = frozenset(dir(builtins))
PY_PYTEST_ATTRS = frozenset({"raises", "approx"})
# what `with pytest.raises(...) as e` may be read through
PY_RAISES_ATTRS = frozenset({"value", "type"})
# attribute names refused on any object: files, processes, by-name formatting
# and lookups, introspection, and the names of risky stdlib modules (a
# repository module may re-export them: `mypkg.os.system`)
PY_BANNED_ATTRS = frozenset(
    {
        # named in the design decision (6 Dec 2026)
        "open",
        "write",
        "format",
        "format_map",
        "touch",
        "rename",
        "replace",
        "unlink",
        "system",
        "exec",
        # evaluation, lookups by string, introspection
        "eval",
        "compile",
        "vformat",
        "Formatter",
        "get_field",
        "get_value",
        "getattr",
        "setattr",
        "attrgetter",
        "methodcaller",
        "resolve_name",
        "import_module",
        "importorskip",
        "getfixturevalue",
        "load_module",
        "exec_module",
        "modules",
        "frame",
        "traceback",
        "tb",
        "excinfo",
        "getrepr",
        "globals",
        "locals",
        "builtins",
        "mock",
        "patch",
        # processes, environment, file system
        "popen",
        "Popen",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "spawn",
        "fork",
        "kill",
        "environ",
        "environb",
        "getenv",
        "putenv",
        "chmod",
        "chown",
        "rmdir",
        "rmtree",
        "symlink",
        "chdir",
        "read_text",
        "read_bytes",
        "write_text",
        "write_bytes",
        "writelines",
        "home",
        "expanduser",
        "mkdir",
        "makedirs",
        "fdopen",
        "urlopen",
        # pathlib (round 4: a repository class may hand out a Path)
        "symlink_to",
        "hardlink_to",
        "link_to",
        "lchmod",
        "readlink",
        "iterdir",
        "rglob",
        "walk",
        # risky modules reached through another module
        "os",
        "sys",
        "subprocess",
        "socket",
        "shutil",
        "pathlib",
        "io",
        "ctypes",
        "posix",
        "nt",
        "importlib",
        "multiprocessing",
        "asyncio",
        "threading",
        "signal",
        "pty",
        "runpy",
        "pickle",
        "marshal",
        "urllib",
        "http",
        "tempfile",
        "glob",
        "inspect",
        "gc",
        "operator",
        "pkgutil",
        "codecs",
        "mmap",
        "fcntl",
        "resource",
        "platform",
        "sysconfig",
        "site",
        "zipimport",
        "webbrowser",
        "ssl",
        "pydoc",
        "shelve",
        "sqlite3",
        "concurrent",
        "logging",
        "requests",
        "httpx",
        "string",
        "typing",
        "dataclasses",
        "functools",
    }
)
# frame / traceback / generator / code object attributes
_PY_INTROSPECTION_PREFIXES = ("tb_", "f_", "gi_", "cr_", "ag_", "co_", "func_")
# packages in the proof interpreter (site-packages comes before the repo on
# sys.path): a repository module with one of these names is not the repo's
PY_RUNNER_PACKAGES = frozenset(
    {"pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "exceptiongroup", "tomli"}
)

_COOKIE = re.compile(r"^[ \t\f]*#.*?coding[:=]", re.MULTILINE)
_DUNDER_TEXT = re.compile(r"__[A-Za-z]\w*__")

# expression nodes a postable test may contain (everything else is refused:
# Lambda, JoinedStr / FormattedValue, NamedExpr, Await, Yield, Starred, ...)
_PY_EXPR_NODES: tuple[type[ast.AST], ...] = (
    ast.Constant,
    ast.Name,
    ast.Attribute,
    ast.Call,
    ast.keyword,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.Subscript,
    ast.Slice,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.IfExp,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
)


def repo_python_modules(root: Path) -> frozenset[str]:
    """Top-level importable names of the repository (root and src/), minus
    the standard library and the proof runner's own packages."""
    names: set[str] = set()
    for base in (root, root / "src"):
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            name = entry.stem if entry.suffix == ".py" and entry.is_file() else entry.name
            if entry.is_dir() and not any(entry.glob("*.py")):
                continue
            if not entry.is_dir() and entry.suffix != ".py":
                continue
            if name.isidentifier() and name.isascii() and not name.startswith("test_ido_proof"):
                names.add(name)
    return frozenset(names - set(sys.stdlib_module_names) - PY_RUNNER_PACKAGES)


# --- resolving the test's imports against the PR head tree -----------------------

# a re-export is not a definition: a name the test imports (or reaches through
# a module) must be a top-level `def` / `class` in that very file. These are
# the only decorators and base classes such a definition may use (each must be
# imported in that file from the named standard-library module); any other
# decorator or base can turn the name into something else (`@lambda f: run`,
# `class run(subprocess.Popen)`).
_PY_SAFE_DECORATORS = frozenset(
    {
        ("dataclasses", "dataclass"),
        ("functools", "total_ordering"),
        ("functools", "cache"),
        ("functools", "lru_cache"),
        ("typing", "final"),
        ("typing", "runtime_checkable"),
        ("enum", "unique"),
    }
)
_PY_SAFE_BASES = frozenset(
    {
        ("enum", "Enum"),
        ("enum", "IntEnum"),
        ("enum", "StrEnum"),
        ("enum", "Flag"),
        ("enum", "IntFlag"),
        ("typing", "NamedTuple"),
        ("typing", "Protocol"),
        ("typing", "Generic"),
        ("typing", "TypedDict"),
        ("abc", "ABC"),
    }
)
_PY_SAFE_BUILTIN_BASES = frozenset({"object"}) | PY_EXCEPTION_NAMES
# a module that rebinds names at run time cannot be resolved statically
_PY_DYNAMIC_CALLS = frozenset({"globals", "vars", "exec", "eval", "setattr", "delattr"})
_PY_DYNAMIC_ATTRS = frozenset({"__dict__", "modules", "__builtins__", "__class__"})
_PY_MAX_SOURCE_BYTES = 2_000_000
_PY_MAX_RESOLVE_DEPTH = 8
# the whole-tree scan for code that patches a repository module or class
_PY_MAX_SCAN_FILES = 20_000
_ANY = "*"  # taint: an unknown module may be patched, nothing resolves
# a dunder read on a repository module / class / function that hands out (or
# rewrites) its namespace or code
_PY_PATCH_DUNDERS = frozenset(
    {
        "__dict__",
        "__setattr__",
        "__delattr__",
        "__code__",
        "__defaults__",
        "__kwdefaults__",
        "__globals__",
        "__class__",
        "__func__",
        "__wrapped__",
        "__getattribute__",
        "__getattr__",
    }
)
# names anywhere in the tree that reach every module (introspection gadgets)
_PY_ANY_NAMES = frozenset({"__builtins__", "__subclasses__", "__globals__", "__loader__"})
_PY_SCAN_EXEC = frozenset({"exec", "eval", "compile"})
# loaders that run a file (any suffix) the scan may not have parsed
_PY_SCAN_LOADERS = frozenset({"exec_module", "load_module", "run_path", "run_module", "exec_"})
_PY_SCAN_NAMESPACE = frozenset({"globals", "locals", "vars"})
_PY_SCAN_SETATTR = frozenset({"setattr", "delattr", "__setattr__", "__delattr__", "patch"})
# a class body may bind a name only to a def / class, a literal, or one of these
_PY_SAFE_CLASS_VALUES = frozenset({("enum", "auto"), ("dataclasses", "field")})
_PY_SAFE_METHOD_DECORATORS = frozenset({"staticmethod", "classmethod", "property"})
_PY_SAFE_FACTORIES = frozenset(
    {"list", "dict", "set", "tuple", "str", "int", "float", "bool", "frozenset", "bytes"}
)


@dataclass(frozen=True)
class _Mod:
    dotted: str
    source: str | None  # repo-relative path of the file that runs on import
    package_dir: str | None  # repo-relative directory when it is a package


@dataclass(frozen=True)
class RepoRef:
    """What a name in the test is bound to: a repository module, or a top-level
    def / class (`dotted` is the module, `name` the definition)."""

    kind: str  # module | definition
    dotted: str
    name: str = ""


class IndexDeadline(TimeoutError):
    """A RepoIndex built with a deadline ran past it (the caller fails closed)."""


class RepoIndex:
    """The PR head tree, for resolving a test's imports with the AST.

    Built from the read-only snapshot (from_root) or, in tests, from a dict of
    {repo-relative path: source} (from_files). Nothing is imported or run.

    deadline (time.monotonic() value, optional): every directory walked and
    file read checks it first and raises IndexDeadline once it has passed."""

    def __init__(
        self,
        *,
        root: Path | None = None,
        files: dict[str, str] | None = None,
        deadline: float | None = None,
    ) -> None:
        self._deadline = deadline
        self._check_deadline()
        self._root = root
        self._files = dict(files or {})
        self._trees: dict[str, ast.Module | None] = {}
        self._taint: frozenset[str] | None = None
        if root is not None:
            self.modules = repo_python_modules(root)
        else:
            tops: set[str] = set()
            for rel in self._files:
                parts = rel.split("/")
                if parts[0] == "src" and len(parts) > 1:
                    parts = parts[1:]
                tops.add(
                    parts[0][:-3] if len(parts) == 1 and parts[0].endswith(".py") else parts[0]
                )
            self.modules = (
                frozenset(n for n in tops if n.isidentifier() and n.isascii())
                - set(sys.stdlib_module_names)
                - PY_RUNNER_PACKAGES
            )

    @classmethod
    def from_root(cls, root: Path, *, deadline: float | None = None) -> RepoIndex:
        return cls(root=root, deadline=deadline)

    def _check_deadline(self) -> None:
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise IndexDeadline("the repository index ran out of time")

    @classmethod
    def from_files(cls, files: dict[str, str]) -> RepoIndex:
        return cls(files=files)

    # --- the tree ---------------------------------------------------------------

    def _kind(self, rel: str) -> str:
        """file | dir | other | '' (absent)."""
        if self._root is not None:
            p = self._root / rel if rel else self._root
            if p.is_symlink():
                return "other"
            if p.is_file():
                return "file"
            if p.is_dir():
                return "dir"
            return "other" if p.exists() else ""
        if rel in self._files:
            return "file"
        prefix = f"{rel}/" if rel else ""
        return "dir" if any(k.startswith(prefix) for k in self._files) else ""

    def _list(self, rel: str) -> set[str]:
        if self._root is not None:
            try:
                return {e.name for e in (self._root / rel).iterdir()}
            except OSError:
                return set()
        prefix = f"{rel}/" if rel else ""
        return {k[len(prefix) :].split("/", 1)[0] for k in self._files if k.startswith(prefix)}

    def _tree(self, rel: str) -> ast.Module | None:
        if rel not in self._trees:
            self._check_deadline()
            tree: ast.Module | None = None
            try:
                if self._root is not None:
                    data = (self._root / rel).read_bytes()
                    if len(data) > _PY_MAX_SOURCE_BYTES:
                        raise ValueError(rel)
                    text = data.decode("utf-8")
                else:
                    text = self._files[rel]
                if not _COOKIE.search("\n".join(text.splitlines()[:2])):
                    tree = ast.parse(text)
            except (OSError, ValueError, SyntaxError, RecursionError, KeyError):
                tree = None
            self._trees[rel] = tree
        return self._trees[rel]

    # --- patching anywhere in the tree -------------------------------------------

    def _py_sources(self) -> list[tuple[str, bytes | None]]:
        """(repo-relative path, source or None when unreadable / too large) of
        every .py file in the tree; None as the path when there are too many."""
        out: list[tuple[str, bytes | None]] = []
        if self._root is None:
            for rel, text in self._files.items():
                if rel.endswith(".py"):
                    out.append((rel, text.encode("utf-8")))
            return out
        root = self._root
        for dirpath, dirnames, filenames in os.walk(root):  # does not follow symlinks
            self._check_deadline()
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                path = Path(dirpath) / fn
                rel = path.relative_to(root).as_posix()
                data: bytes | None = None
                try:
                    if not path.is_symlink() and path.stat().st_size <= _PY_MAX_SOURCE_BYTES:
                        data = path.read_bytes()
                except OSError:
                    data = None
                out.append((rel, data))
                if len(out) > _PY_MAX_SCAN_FILES:
                    return [("", None)]
        return out

    def tainted(self) -> frozenset[str]:
        """Dotted paths (modules, classes, functions) that some file in the
        head tree patches: stores or deletes an attribute on, hands to
        setattr / patch, reaches through importlib / __import__ / sys.modules,
        or passes around as a value (a module). _ANY: anything may be patched."""
        if self._taint is None:
            taint: set[str] = set()
            for rel, data in self._py_sources():
                self._check_deadline()
                if data is None:
                    taint.add(_ANY)
                    break
                try:
                    # bytes: decoded exactly as the interpreter would (BOM, coding cookie)
                    tree = ast.parse(data)
                except (SyntaxError, ValueError, RecursionError):
                    taint.add(_ANY)
                    break
                _TaintScan(self, rel, tree, taint).run()
                if _ANY in taint:
                    break
            self._taint = frozenset(taint)
        return self._taint

    def patched(self, dotted: str) -> bool:
        """True when dotted, or a module / class it lives in, is patched."""
        taint = self.tainted()
        if _ANY in taint:
            return True
        parts = dotted.split(".")
        return any(".".join(parts[:i]) in taint for i in range(1, len(parts) + 1))

    def is_module(self, dotted: str) -> bool:
        return self.module(dotted) is not None

    # --- modules ----------------------------------------------------------------

    def _entry(self, directory: str, part: str, dotted: str) -> _Mod | None:
        """The module `part` in `directory`, or None when it is absent or the
        import system could load something other than its .py source (an
        extension module, a stray .pyc, a __pycache__, a dir AND a .py)."""
        names = self._list(directory)
        if "__pycache__" in names:
            return None
        for n in names:
            if n.split(".", 1)[0] == part and n not in (part, f"{part}.py", f"{part}.pyi"):
                return None
        join = f"{directory}/" if directory else ""
        is_dir = part in names and self._kind(join + part) == "dir"
        is_file = f"{part}.py" in names and self._kind(f"{join}{part}.py") == "file"
        if part in names and not is_dir:
            return None  # a symlink, device or file without a suffix
        if is_dir and is_file:
            return None
        if is_dir:
            pkg = join + part
            inner = self._list(pkg)
            if "__pycache__" in inner or any(
                n.startswith("__init__.") and n not in ("__init__.py", "__init__.pyi")
                for n in inner
            ):
                return None
            init = f"{pkg}/__init__.py"
            if "__init__.py" in inner:
                if self._kind(init) != "file":
                    return None
                return _Mod(dotted, init, pkg)
            return _Mod(dotted, None, pkg)  # a namespace package: nothing runs
        if is_file:
            return _Mod(dotted, f"{join}{part}.py", None)
        return None

    def module(self, dotted: str) -> _Mod | None:
        """The repository module `dotted` (every package on the way may hand
        out its submodule only: see _submodule_ok), or None."""
        parts = dotted.split(".")
        if parts[0] not in self.modules or not all(p.isidentifier() and p.isascii() for p in parts):
            return None
        found = [
            m
            for m in (self._entry("", parts[0], parts[0]), self._entry("src", parts[0], parts[0]))
            if m
        ]
        # absent, or both at the root and in src/ (which wins depends on the path)
        if len(found) != 1:
            return None
        mod = found[0]
        for part in parts[1:]:
            sub = self.submodule(mod, part)
            if sub is None:
                return None
            mod = sub
        return mod

    def submodule(self, pkg: _Mod, part: str) -> _Mod | None:
        """pkg.part when it is a submodule AND the package's __init__ does not
        bind `part` to anything else (`from pkg import part` takes the
        package attribute first)."""
        if pkg.package_dir is None:
            return None
        sub = self._entry(pkg.package_dir, part, f"{pkg.dotted}.{part}")
        if sub is None:
            return None
        if pkg.source is not None:
            tree = self._tree(pkg.source)
            if tree is None or _module_is_dynamic(tree):
                return None
            for node in _bindings(tree, part):
                if not _self_import(node, pkg.dotted, part):
                    return None
        return sub

    # --- definitions ------------------------------------------------------------

    def definition_problem(self, mod: _Mod, name: str, depth: int = 0) -> str:
        """'' when `name` is a top-level def / class of mod's file and nothing
        else in that file binds it; else why not."""
        where = mod.source or mod.dotted
        if mod.source is None:
            return f"{name} is not defined in {where} (a namespace package)"
        tree = self._tree(mod.source)
        if tree is None:
            return f"{where} could not be parsed"
        if _module_is_dynamic(tree):
            return f"{where} rebinds names at run time (globals / setattr / exec / star import)"
        nodes = _bindings(tree, name)
        defs = [
            n for n in nodes if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        ]
        if not defs or len(defs) != len(nodes):
            return (
                f"{name} is not a function or class defined in {where} "
                "(an import or assignment re-export is not postable)"
            )
        if depth > _PY_MAX_RESOLVE_DEPTH:
            return f"{name} has too deep a class hierarchy"
        for node in defs:
            if node not in tree.body:
                return f"{name} is defined conditionally in {where}"
            for deco in node.decorator_list:
                if _std_ref(tree, deco, allow_call=True) not in _PY_SAFE_DECORATORS:
                    return f"{name} in {where} has a decorator Ido cannot vet"
            if isinstance(node, ast.ClassDef):
                if node.keywords:
                    return f"{name} in {where} has a metaclass or class keywords"
                for base in node.bases:
                    problem = self._base_problem(mod, tree, base, depth + 1)
                    if problem:
                        return f"{name} in {where}: {problem}"
                problem = _class_body_problem(tree, node)
                if problem:
                    return f"{name} in {where}: {problem}"
        full = f"{mod.dotted}.{name}"
        # a patched member (C.run.x = ...) refuses the class: an instance
        # (`C().run`) reaches it without the member check
        if self.patched(full) or any(t.startswith(f"{full}.") for t in self.tainted()):
            return (
                f"code in the repository patches {mod.dotted}.{name} or its module "
                "(an attribute store, setattr / patch, importlib / sys.modules, "
                "or the module passed around as a value)"
            )
        return ""

    def member_problem(self, ref: RepoRef, path: list[str]) -> str:
        """'' when `Name.a.b...` is usable, where Name is the definition ref and
        path the attributes read off it. A class member is usable only when it
        is a def / nested class / literal bound once in that very class body
        (an inherited, rebound or patched member is not). Attributes of a
        function or a literal are not resolved further."""
        mod = self.module(ref.dotted)
        tree = self._tree(mod.source) if mod is not None and mod.source else None
        nodes = _bindings(tree, ref.name) if tree is not None else []
        if len(nodes) != 1:
            return f"{ref.dotted}.{ref.name} cannot be resolved"
        node = nodes[0]
        dotted = f"{ref.dotted}.{ref.name}"
        for attr in path:
            if not isinstance(node, ast.ClassDef):
                return ""
            owner = dotted
            dotted = f"{dotted}.{attr}"
            bound = _bindings(ast.Module(body=node.body, type_ignores=[]), attr)
            member = bound[0] if len(bound) == 1 else None
            if member is None or not (
                member in node.body
                or any(
                    isinstance(s, ast.Assign | ast.AnnAssign) and member in _assigned(s)
                    for s in node.body
                )
            ):
                return (
                    f"{attr} is not a def, nested class or literal defined once in the class "
                    f"body of {owner} (inherited and rebound members are not postable)"
                )
            if self.patched(dotted):
                return f"code in the repository patches {dotted}"
            if not isinstance(member, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                return ""  # a literal
            node = member
        return ""

    def _base_problem(self, mod: _Mod, tree: ast.Module, base: ast.expr, depth: int) -> str:
        target = base.value if isinstance(base, ast.Subscript) else base
        if _std_ref(tree, target, allow_call=False) in _PY_SAFE_BASES:
            return ""
        if not isinstance(target, ast.Name):
            return "a base class Ido cannot vet"
        bound = _bindings(tree, target.id)
        if not bound and target.id in _PY_SAFE_BUILTIN_BASES:
            return ""
        if len(bound) == 1 and isinstance(bound[0], ast.ImportFrom):
            # a base imported from another repository module: resolve it there
            imp = bound[0]
            src = _absolute_from(imp, mod)
            alias = next(a for a in imp.names if (a.asname or a.name) == target.id)
            other = self.module(src) if src else None
            if other is None:
                return f"the base class {target.id} is not from the repository"
            return self.definition_problem(other, alias.name, depth)
        return self.definition_problem(mod, target.id, depth)


def _assigned(stmt: ast.Assign | ast.AnnAssign) -> list[ast.expr]:
    return list(stmt.targets) if isinstance(stmt, ast.Assign) else [stmt.target]


def _literal(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        return isinstance(node.operand, ast.Constant)
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return all(_literal(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(k is not None and _literal(k) for k in node.keys) and all(
            _literal(v) for v in node.values
        )
    return False


def _class_value_ok(tree: ast.Module, node: ast.expr) -> bool:
    """A literal, `auto()`, or `field(...)` whose arguments are literals or a
    builtin container type (`default_factory=list`)."""
    if _literal(node):
        return True
    if not isinstance(node, ast.Call):
        return False
    if _std_ref(tree, node.func, allow_call=False) not in _PY_SAFE_CLASS_VALUES:
        return False
    values = [*node.args, *(k.value for k in node.keywords)]
    if any(k.arg is None for k in node.keywords):
        return False
    return all(
        _literal(v)
        or (isinstance(v, ast.Name) and v.id in _PY_SAFE_FACTORIES and not _bindings(tree, v.id))
        for v in values
    )


def _class_body_problem(tree: ast.Module, cls: ast.ClassDef, depth: int = 0) -> str:
    """'' when every statement of the class body binds a def, a nested class
    or a vetted value, so no member of the class is a foreign callable
    (`run = os.system`, `run = staticmethod(subprocess.run)`, `@foreign def`)."""
    if depth > _PY_MAX_RESOLVE_DEPTH:
        return "classes nested too deeply"
    body = ast.Module(body=cls.body, type_ignores=[])
    for stmt in cls.body:
        if isinstance(stmt, ast.Pass) or (
            isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        ):
            continue
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            for deco in stmt.decorator_list:
                if _std_ref(tree, deco, allow_call=True) in _PY_SAFE_DECORATORS:
                    continue
                if (
                    isinstance(deco, ast.Name)
                    and deco.id in _PY_SAFE_METHOD_DECORATORS
                    and not _bindings(tree, deco.id)
                    and not _bindings(body, deco.id)
                ):
                    continue
                if (
                    isinstance(deco, ast.Attribute)
                    and deco.attr in ("setter", "getter", "deleter")
                    and isinstance(deco.value, ast.Name)
                    and all(isinstance(b, ast.FunctionDef) for b in _bindings(body, deco.value.id))
                ):
                    continue
                return f"{cls.name}.{stmt.name} has a decorator Ido cannot vet"
            continue
        if isinstance(stmt, ast.ClassDef):
            if stmt.keywords or any(
                _std_ref(tree, d, allow_call=True) not in _PY_SAFE_DECORATORS
                for d in stmt.decorator_list
            ):
                return f"the nested class {cls.name}.{stmt.name} has a decorator or keywords"
            for base in stmt.bases:
                ok = _std_ref(tree, base, allow_call=False) in _PY_SAFE_BASES or (
                    isinstance(base, ast.Name)
                    and base.id in _PY_SAFE_BUILTIN_BASES
                    and not _bindings(tree, base.id)
                    and not _bindings(body, base.id)
                )
                if not ok:
                    return f"the nested class {cls.name}.{stmt.name} has a base Ido cannot vet"
            problem = _class_body_problem(tree, stmt, depth + 1)
            if problem:
                return problem
            continue
        if isinstance(stmt, ast.Assign | ast.AnnAssign):
            if not all(isinstance(t, ast.Name) for t in _assigned(stmt)):
                return f"the class body of {cls.name} assigns to something other than a name"
            if stmt.value is not None and not _class_value_ok(tree, stmt.value):
                names = ", ".join(t.id for t in _assigned(stmt) if isinstance(t, ast.Name))
                return (
                    f"the class body of {cls.name} binds {names} to a value Ido cannot vet "
                    "(only defs, nested classes, literals, auto() and field())"
                )
            continue
        return f"the class body of {cls.name} has a {type(stmt).__name__} statement"
    return ""


def _file_module(rel: str) -> _Mod | None:
    """The module a repository file is imported as (root or src/ layout)."""
    parts = rel.split("/")
    if parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    if not parts[-1].endswith(".py"):
        return None
    parts[-1] = parts[-1][:-3]
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts = parts[:-1]
    if not parts or not all(p.isidentifier() and p.isascii() for p in parts):
        return None
    dotted = ".".join(parts)
    return _Mod(dotted, rel, rel.rsplit("/", 1)[0] if is_pkg else None)


class _TaintScan:
    """One file of the head tree: which repository modules / classes /
    functions it patches (see RepoIndex.tainted). Every name an import binds
    anywhere in the file counts as that alias in every scope (conservative)."""

    def __init__(self, repo: RepoIndex, rel: str, tree: ast.Module, taint: set[str]) -> None:
        self.repo = repo
        self.tree = tree
        self.taint = taint
        self.mod = _file_module(rel)
        self.aliases: dict[str, set[str]] = {}
        self.parents: dict[int, ast.AST] = {}
        self.memo: dict[int, frozenset[str]] = {}

    def _alias(self, name: str, dotted: str) -> None:
        if dotted:
            self.aliases.setdefault(name, set()).add(dotted)

    def run(self) -> None:
        tree = self.tree
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[id(child)] = parent
            if isinstance(parent, ast.Import):
                for alias in parent.names:
                    if alias.asname:
                        self._alias(alias.asname, alias.name)
                    else:
                        top = alias.name.split(".", 1)[0]
                        self._alias(top, top)
            elif isinstance(parent, ast.ImportFrom):
                src = _absolute_from(parent, self.mod) if self.mod else (parent.module or "")
                if parent.level and not self.mod:
                    src = ""
                for alias in parent.names:
                    if alias.name != "*" and src:
                        self._alias(alias.asname or alias.name, f"{src}.{alias.name}")
        if self.mod is not None:
            for stmt in tree.body:
                if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    self._alias(stmt.name, f"{self.mod.dotted}.{stmt.name}")
        for node in ast.walk(tree):
            self._visit(node)

    def _add(self, paths: frozenset[str] | set[str]) -> None:
        self.taint.update(paths)

    def _resolve(self, node: ast.AST) -> frozenset[str]:
        key = id(node)
        if key not in self.memo:
            self.memo[key] = frozenset()  # cycles cannot happen in a tree; guard anyway
            self.memo[key] = self._resolve_uncached(node)
        return self.memo[key]

    def _resolve_uncached(self, node: ast.AST) -> frozenset[str]:
        if isinstance(node, ast.Name):
            return frozenset(self.aliases.get(node.id, ()))
        if isinstance(node, ast.Attribute):
            return frozenset(
                _ANY if d == _ANY else f"{d}.{node.attr}" for d in self._resolve(node.value)
            )
        if isinstance(node, ast.Call):
            func = node.func
            importer = isinstance(func, ast.Name) and func.id == "__import__"
            importer = importer or "importlib.import_module" in self._resolve(func)
            if not importer:
                return frozenset()
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return frozenset({arg.value, arg.value.split(".", 1)[0]})
            return frozenset({_ANY})
        if isinstance(node, ast.Subscript) and "sys.modules" in self._resolve(node.value):
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                return frozenset({key.value})
            if isinstance(key, ast.Name) and key.id == "__name__" and self.mod is not None:
                return frozenset({self.mod.dotted})
            return frozenset({_ANY})
        return frozenset()

    def _modules_in(self, paths: frozenset[str]) -> set[str]:
        return {p for p in paths if p == _ANY or self.repo.is_module(p)}

    def _visit(self, node: ast.AST) -> None:
        parent = self.parents.get(id(node))
        if isinstance(node, ast.Name) and node.id in _PY_ANY_NAMES:
            self._add({_ANY})
        if isinstance(node, ast.Attribute):
            if node.attr in _PY_ANY_NAMES:
                self._add({_ANY})
            if isinstance(node.ctx, ast.Store | ast.Del):
                # `m.f = ...` / `del m.f` / `C.run = ...`: the target's owner is patched
                self._add(self._resolve(node.value))
            elif node.attr in _PY_PATCH_DUNDERS:
                self._add(self._resolve(node.value))
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and "sys.modules" in self._resolve(node.value)
        ):
            self._add(self._resolve(node))  # a module replaced in sys.modules
        if isinstance(node, ast.Call):
            self._visit_call(node)
        if not isinstance(node, ast.expr) or isinstance(node, ast.Starred):
            return
        paths = self._resolve(node)
        if not paths:
            return
        if "sys.modules" in paths:
            # `"x" in sys.modules` reads nothing; a subscript is resolved; any
            # other use (.get / .values / passed on) may hand out a module
            if not isinstance(parent, ast.Compare | ast.Subscript):
                self._add({_ANY})
            return
        if isinstance(parent, ast.Attribute) and parent.value is node:
            return
        if isinstance(parent, ast.Call) and parent.func is node:
            return
        if isinstance(node, ast.Name | ast.Attribute) and not isinstance(node.ctx, ast.Load):
            return
        # a module object used as a value (assigned, passed, returned): whoever
        # receives it may patch it
        self._add(self._modules_in(paths))

    def _visit_call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else ""
        attr = func.attr if isinstance(func, ast.Attribute) else ""
        if name in _PY_SCAN_EXEC or (name or attr) in _PY_SCAN_LOADERS:
            self._add({_ANY})
            return
        if name in _PY_SCAN_NAMESPACE and not node.args:
            # globals() / vars(): every module this file names may be reached
            for paths in self.aliases.values():
                self._add(paths)
            if self.mod is not None:
                self._add({self.mod.dotted})
            return
        patch_object = (
            attr in ("object", "multiple", "dict")
            and isinstance(func, ast.Attribute)
            and (
                (isinstance(func.value, ast.Name) and func.value.id == "patch")
                or (isinstance(func.value, ast.Attribute) and func.value.attr == "patch")
            )
        )
        if (name or attr) in _PY_SCAN_SETATTR or patch_object or name == "vars":
            if not node.args:
                return
            first = node.args[0]
            self._add(self._resolve(first))
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                # monkeypatch.setattr("pkg.mod.f", ...) / patch("pkg.mod.f")
                text = first.value
                if text.split(".", 1)[0] in self.repo.modules:
                    self._add({text, text.rsplit(".", 1)[0]})


class _NamesOnly(RepoIndex):
    """Module names without the tree: nothing resolves (fail closed)."""

    def __init__(self, modules: frozenset[str]) -> None:
        super().__init__(files={})
        self.modules = modules

    def module(self, dotted: str) -> _Mod | None:
        return None


def _absolute_from(imp: ast.ImportFrom, mod: _Mod) -> str:
    """The absolute module of `from ... import`, resolved against mod."""
    if not imp.level:
        return imp.module or ""
    pkg = mod.dotted.split(".") if mod.package_dir is not None else mod.dotted.split(".")[:-1]
    if imp.level - 1 > len(pkg) - 1:
        return ""
    base = pkg[: len(pkg) - (imp.level - 1)]
    return ".".join([*base, *([imp.module] if imp.module else [])])


def _self_import(node: ast.AST, pkg: str, part: str) -> bool:
    """`from . import part` / `from pkg import part` / `import pkg.part` in pkg's __init__."""
    if isinstance(node, ast.ImportFrom):
        same = (node.level == 1 and node.module is None) or (node.level == 0 and node.module == pkg)
        return same and any(a.name == part and a.asname is None for a in node.names)
    return False


def _std_ref(tree: ast.Module, node: ast.expr, *, allow_call: bool) -> tuple[str, str] | None:
    """(stdlib module, name) when node is `name` imported with `from mod import
    name` (only binding) or `mod.name` with `import mod` (only binding)."""
    if allow_call and isinstance(node, ast.Call):
        if not all(
            isinstance(k.value, ast.Constant) and k.arg is not None for k in node.keywords
        ) or not all(isinstance(a, ast.Constant) for a in node.args):
            return None
        node = node.func
    if isinstance(node, ast.Name):
        bound = _bindings(tree, node.id)
        if len(bound) != 1 or not isinstance(bound[0], ast.ImportFrom) or bound[0].level:
            return None
        imp = bound[0]
        for alias in imp.names:
            if (alias.asname or alias.name) == node.id:
                return (imp.module or "", alias.name)
        return None
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        bound = _bindings(tree, node.value.id)
        if len(bound) != 1 or not isinstance(bound[0], ast.Import):
            return None
        for alias in bound[0].names:
            if (alias.asname or alias.name) == node.value.id and "." not in alias.name:
                return (alias.name, node.attr)
    return None


def _bindings(tree: ast.Module, name: str) -> list[ast.AST]:
    """Every statement / node that binds `name` in the module's global scope
    (conservative: a comprehension variable or walrus anywhere counts, and
    `global name` in any function counts)."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if node.name == name:
                out.append(node)
            # decorators, defaults, bases run in the module scope; bodies do not
            stack.extend(node.decorator_list)
            if isinstance(node, ast.ClassDef):
                stack.extend(node.bases)
                stack.extend(k.value for k in node.keywords)
            else:
                stack.extend(d for d in node.args.defaults)
                stack.extend(d for d in node.args.kw_defaults if d is not None)
            for inner in ast.walk(node):
                scoped = isinstance(inner, ast.Global | ast.Nonlocal) and name in inner.names
                walrus = isinstance(inner, ast.NamedExpr) and inner.target.id == name
                if scoped or walrus:
                    out.append(inner)
            continue
        if isinstance(node, ast.Lambda):
            stack.extend(d for d in node.args.defaults)
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if bound == name or alias.name == "*":
                    out.append(node)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            if node.id == name:
                out.append(node)
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
            if node.name == name:
                out.append(node)
        elif isinstance(node, ast.MatchMapping):
            if node.rest == name:
                out.append(node)
        elif sys.version_info >= (3, 12) and isinstance(node, ast.TypeAlias):
            if isinstance(node.name, ast.Name) and node.name.id == name:
                out.append(node)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and isinstance(node.value, ast.Name)
            and node.value.id == name
        ):
            # `run.__call__ = ...` / `run.x = ...`: the definition is altered
            out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _module_is_dynamic(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _PY_DYNAMIC_CALLS
        ):
            return True
        if isinstance(node, ast.Attribute) and node.attr in _PY_DYNAMIC_ATTRS:
            return True
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            return True
    return False


class _PyRefused(Exception):
    pass


def _repo_module_ok(name: str, repo_modules: frozenset[str]) -> bool:
    parts = name.split(".")
    return parts[0] in repo_modules and all(
        part.isidentifier() and not part.startswith("_") and part not in PY_BANNED_ATTRS
        for part in parts
    )


def _check_attr_name(attr: str) -> None:
    if attr.startswith("_"):
        raise _PyRefused(f"the test uses .{attr} (dunder or private attribute)")
    if attr in PY_BANNED_ATTRS or attr.startswith(_PY_INTROSPECTION_PREFIXES):
        raise _PyRefused(f"the test uses .{attr}")


def _check_local_name(name: str, protected: set[str]) -> None:
    if (name.startswith("_") and name != "_") or name.endswith("__"):
        raise _PyRefused(f"the test binds the name {name}")
    if name in PY_BUILTIN_NAMES or name in protected:
        raise _PyRefused(f"the test rebinds {name}")


def _store_names(target: ast.expr) -> list[str]:
    """Names bound by an assignment / for target: a name or a flat tuple of names."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Tuple | ast.List) and all(
        isinstance(e, ast.Name) for e in target.elts
    ):
        return [e.id for e in target.elts if isinstance(e, ast.Name)]
    raise _PyRefused("the test assigns to something other than plain names")


class _PyTestChecker:
    """Checks one `def test_*():` against the grammar."""

    def __init__(
        self,
        func: ast.FunctionDef,
        repo_names: dict[str, RepoRef],
        uses_pytest: bool,
        repo: RepoIndex,
    ) -> None:
        self.func = func
        self.repo_names = repo_names
        self.uses_pytest = uses_pytest
        self.repo = repo
        self.locals: set[str] = set()
        self.raises_names: set[str] = set()
        self.parents: dict[ast.AST, ast.AST] = {}

    def run(self) -> None:
        func = self.func
        if func.decorator_list:
            raise _PyRefused("the test uses a decorator")
        a = func.args
        if a.posonlyargs or a.args or a.kwonlyargs or a.vararg or a.kwarg:
            raise _PyRefused(f"{func.name} takes arguments (fixtures are not allowed)")
        if func.returns is not None or func.type_comment:
            raise _PyRefused("the test has annotations")
        for parent in ast.walk(func):
            for child in ast.iter_child_nodes(parent):
                self.parents[child] = parent
        protected = set(self.repo_names) | {"pytest"}
        # pass 0: `with pytest.raises(...) as e` names, before any statement is
        # checked (a loop can read e before the `with` that binds it)
        raises_targets: set[int] = set()
        for node in ast.walk(func):
            if isinstance(node, ast.With):
                for item in node.items:
                    if isinstance(item.optional_vars, ast.Name):
                        self.raises_names.add(item.optional_vars.id)
                        raises_targets.add(id(item.optional_vars))
        # pass 1: every name the test binds (statements and comprehensions)
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
                _check_local_name(node.id, protected)
                if node.id in self.raises_names and id(node) not in raises_targets:
                    raise _PyRefused(f"the test binds {node.id} outside `pytest.raises(...) as`")
                self.locals.add(node.id)
        self._stmts(func.body, top=True)

    # --- statements -------------------------------------------------------------

    def _stmts(self, body: list[ast.stmt], *, top: bool = False) -> None:
        for i, stmt in enumerate(body):
            if top and i == 0 and _is_docstring(stmt):
                continue
            self._stmt(stmt)

    def _stmt(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.Assign):
            if stmt.type_comment:
                raise _PyRefused("the test has a type comment")
            for target in stmt.targets:
                self._target(target)
            self._expr(stmt.value)
        elif isinstance(stmt, ast.AugAssign):
            if not isinstance(stmt.target, ast.Name):
                raise _PyRefused("the test augments something other than a plain name")
            self._expr(stmt.value)
        elif isinstance(stmt, ast.Expr):
            self._expr(stmt.value)
        elif isinstance(stmt, ast.Assert):
            self._expr(stmt.test)
            if stmt.msg is not None:
                self._expr(stmt.msg)
        elif isinstance(stmt, ast.Pass):
            pass
        elif isinstance(stmt, ast.If):
            self._expr(stmt.test)
            self._stmts(stmt.body)
            self._stmts(stmt.orelse)
        elif isinstance(stmt, ast.For):
            if stmt.orelse or stmt.type_comment:
                raise _PyRefused("the test uses for / else")
            _store_names(stmt.target)
            self._expr(stmt.iter)
            self._stmts(stmt.body)
        elif isinstance(stmt, ast.With):
            if stmt.type_comment:
                raise _PyRefused("the test has a type comment")
            for item in stmt.items:
                if not self._is_pytest_call(item.context_expr, "raises"):
                    raise _PyRefused("`with` is only allowed as `with pytest.raises(...)`")
                self._expr(item.context_expr)
                if item.optional_vars is not None and not isinstance(item.optional_vars, ast.Name):
                    raise _PyRefused("`with pytest.raises(...) as` binds a plain name only")
            self._stmts(stmt.body)
        else:
            raise _PyRefused(f"the test uses a {type(stmt).__name__} statement")

    def _target(self, target: ast.expr) -> None:
        if isinstance(target, ast.Subscript):
            self._expr(target.value)
            self._expr(target.slice)
            return
        _store_names(target)

    # --- expressions ------------------------------------------------------------

    def _is_pytest_call(self, node: ast.expr, attr: str) -> bool:
        return (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "pytest"
            and node.func.attr == attr
            and self.uses_pytest
        )

    def _expr(self, root: ast.expr) -> None:
        for node in ast.walk(root):
            if not isinstance(node, _PY_EXPR_NODES):
                raise _PyRefused(f"the test uses {type(node).__name__}")
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                self._load(node)
            elif isinstance(node, ast.Attribute):
                self._attribute(node)
            elif isinstance(node, ast.keyword):
                if node.arg is None:
                    raise _PyRefused("the test passes **kwargs")
                if node.arg.startswith("_"):
                    raise _PyRefused(f"the test uses the keyword {node.arg}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _DUNDER_TEXT.search(node.value):
                    raise _PyRefused("a string in the test names a dunder attribute")
            elif isinstance(node, ast.comprehension):
                if node.is_async:
                    raise _PyRefused("the test uses an async comprehension")
                _store_names(node.target)

    def _load(self, node: ast.Name) -> None:
        name = node.id
        owner = self.parents.get(node)
        if name == "pytest":
            if not (
                self.uses_pytest
                and isinstance(owner, ast.Attribute)
                and owner.value is node
                and owner.attr in PY_PYTEST_ATTRS
                and isinstance(self.parents.get(owner), ast.Call)
                and getattr(self.parents.get(owner), "func", None) is owner
            ):
                raise _PyRefused(
                    "pytest is only allowed as pytest.raises(...) / pytest.approx(...)"
                )
            return
        if name in self.raises_names:
            if not (
                isinstance(owner, ast.Attribute)
                and owner.value is node
                and owner.attr in PY_RAISES_ATTRS
            ):
                raise _PyRefused(f"`{name}` from pytest.raises is only usable as .value / .type")
            return
        ref = self.repo_names.get(name)
        if ref is not None:
            if ref.kind == "module":
                self._module_chain(node, ref)
            else:
                self._member_chain(node, ref)
            return
        if name in self.locals:
            return
        if name in PY_ALLOWED_BUILTINS or name in PY_EXCEPTION_NAMES:
            if isinstance(owner, ast.Attribute) and owner.value is node:
                raise _PyRefused(f"the test uses an attribute of the builtin {name}")
            return
        raise _PyRefused(f"the test uses {name} (not imported from the repository or allowed)")

    def _module_chain(self, node: ast.Name, ref: RepoRef) -> None:
        """A module name is usable only as `mod.sub.definition`: the chain must
        reach a top-level def / class of a repository file."""
        mod = self.repo.module(ref.dotted)
        cur: ast.expr = node
        while mod is not None:
            owner = self.parents.get(cur)
            if not (isinstance(owner, ast.Attribute) and owner.value is cur):
                raise _PyRefused(
                    f"the test uses the module {mod.dotted} as a value "
                    "(only its functions and classes are usable)"
                )
            attr = owner.attr
            sub = self.repo.submodule(mod, attr)
            if sub is not None:
                mod, cur = sub, owner
                continue
            problem = self.repo.definition_problem(mod, attr)
            if problem:
                raise _PyRefused(f"the test uses {mod.dotted}.{attr}: {problem}")
            self._member_chain(owner, RepoRef("definition", mod.dotted, attr))
            return
        raise _PyRefused(f"the test uses {ref.dotted}, which Ido cannot resolve in the repository")

    def _member_chain(self, node: ast.expr, ref: RepoRef) -> None:
        """`Def.a.b`: a class member must be defined in that class body."""
        path: list[str] = []
        cur = node
        while True:
            owner = self.parents.get(cur)
            if not (isinstance(owner, ast.Attribute) and owner.value is cur):
                break
            path.append(owner.attr)
            cur = owner
        if path:
            problem = self.repo.member_problem(ref, path)
            if problem:
                raise _PyRefused(f"the test uses {ref.name}.{'.'.join(path)}: {problem}")

    def _attribute(self, node: ast.Attribute) -> None:
        _check_attr_name(node.attr)
        base = node.value
        if isinstance(base, ast.Constant | ast.JoinedStr):
            raise _PyRefused(f"the test uses .{node.attr} on a literal")
        if isinstance(base, ast.Name):
            return  # checked by _load (pytest / builtins / repo names / locals)
        if not isinstance(base, ast.Attribute | ast.Call | ast.Subscript):
            raise _PyRefused(f"the test uses .{node.attr} on a {type(base).__name__}")


def _is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _vet_python(code: str, repo: RepoIndex) -> None:
    repo_modules = repo.modules
    if "﻿" in code:
        raise _PyRefused("the test contains a byte-order mark")
    if _COOKIE.search("\n".join(code.splitlines()[:2])):
        raise _PyRefused("the test declares a source encoding (coding cookie)")
    try:
        tree = ast.parse(code, type_comments=True)
    except SyntaxError as exc:
        raise _PyRefused(f"the test is not valid Python: {exc.msg} (line {exc.lineno})") from None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type == tokenize.NAME and not tok.string.isascii():
                raise _PyRefused(f"the test uses a non-ASCII identifier ({tok.string!r})")
    except (tokenize.TokenError, SyntaxError):
        raise _PyRefused("the test could not be tokenized") from None

    repo_names: dict[str, RepoRef] = {}
    uses_pytest = False
    tests: list[ast.FunctionDef] = []
    for i, stmt in enumerate(tree.body):
        if i == 0 and _is_docstring(stmt):
            continue
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "pytest" and alias.asname is None:
                    uses_pytest = True
                    continue
                if not _repo_module_ok(alias.name, repo_modules):
                    raise _PyRefused(f"the test imports {alias.name} (not a repository module)")
                if repo.module(alias.name) is None:
                    raise _PyRefused(f"the test imports {alias.name}, which Ido cannot resolve")
                if alias.asname:
                    repo_names[alias.asname] = RepoRef("module", alias.name)
                else:
                    top = alias.name.split(".", 1)[0]
                    repo_names[top] = RepoRef("module", top)
        elif isinstance(stmt, ast.ImportFrom):
            mod = stmt.module or ""
            if stmt.level:
                raise _PyRefused("the test uses a relative import")
            if not _repo_module_ok(mod, repo_modules):
                raise _PyRefused(f"the test imports from {mod} (not a repository module)")
            for alias in stmt.names:
                if alias.name == "*":
                    raise _PyRefused(f"the test uses a star import from {mod}")
                for name in (alias.name, alias.asname or alias.name):
                    if name.startswith("_") or name in PY_BANNED_ATTRS:
                        raise _PyRefused(f"the test imports {name} from {mod}")
                repo_names[alias.asname or alias.name] = _resolve_from(repo, mod, alias.name)
        elif isinstance(stmt, ast.FunctionDef):
            if not stmt.name.startswith("test_"):
                raise _PyRefused(f"the test defines {stmt.name} (only test_* functions)")
            tests.append(stmt)
        else:
            raise _PyRefused(f"the test has a top-level {type(stmt).__name__}")
    clash = set(repo_names) & (PY_BUILTIN_NAMES | {"pytest"})
    if clash:
        raise _PyRefused(f"the test imports a name that shadows {sorted(clash)[0]}")
    for name in repo_names:
        if name.endswith("__"):
            raise _PyRefused(f"the test imports {name}")
    if not tests:
        raise _PyRefused("the test has no test_* function")
    names = [t.name for t in tests]
    if len(set(names)) != len(names):
        raise _PyRefused("two test functions share a name")
    if set(repo_names) & set(names):
        raise _PyRefused("a test function shadows an import")
    for func in tests:
        _PyTestChecker(func, repo_names, uses_pytest, repo).run()


def _resolve_from(repo: RepoIndex, mod: str, name: str) -> RepoRef:
    """`from mod import name`: a submodule, or a def / class defined in mod's file."""
    module = repo.module(mod)
    if module is None:
        raise _PyRefused(f"the test imports from {mod}, which Ido cannot resolve in the repository")
    if repo.submodule(module, name) is not None:
        return RepoRef("module", f"{mod}.{name}")
    problem = repo.definition_problem(module, name)
    if problem:
        raise _PyRefused(f"the test imports {name} from {mod}: {problem}")
    return RepoRef("definition", mod, name)


def vet_python_test(code: str, repo: RepoIndex | frozenset[str] = frozenset()) -> str:
    """'' when the test fits the postable grammar, else why not.

    repo: the PR head tree (RepoIndex). A bare set of module names has no
    sources, so every repository import is refused (fail closed)."""
    index = repo if isinstance(repo, RepoIndex) else _NamesOnly(repo)
    try:
        _vet_python(code, index)
    except _PyRefused as exc:
        return str(exc)
    except RecursionError:
        return "the test is nested too deeply"
    return ""


# --- javascript / typescript -----------------------------------------------------

JS_BANNED_IDENTS = frozenset(
    {
        "process",
        "globalThis",
        "global",
        "window",
        "Function",
        "AsyncFunction",
        "GeneratorFunction",
        "eval",
        "constructor",
        "prototype",
        "module",
        "exports",
        "Reflect",
        "WebAssembly",
        "Deno",
        "Bun",
        "fetch",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
        "Worker",
        "SharedWorker",
        "importScripts",
        "localStorage",
        "sessionStorage",
        "navigator",
        "getOwnPropertyDescriptor",
        "getOwnPropertyDescriptors",
        "getOwnPropertyNames",
        "prepareStackTrace",
        "getThis",
        "getFunction",
        "caller",
        "callee",
        "with",
        "createRequire",
        "getBuiltinModule",
        # file system (a repository module may hand one out)
        "fs",
        "readFile",
        "readFileSync",
        "writeFile",
        "writeFileSync",
        "appendFile",
        "appendFileSync",
        "openSync",
        "createReadStream",
        "createWriteStream",
        "readdir",
        "readdirSync",
        "unlink",
        "unlinkSync",
        "rmSync",
        "rmdirSync",
        "mkdirSync",
        "copyFileSync",
        "renameSync",
        "symlinkSync",
        "chmodSync",
        "homedir",
        "tmpdir",
        "execSync",
        "spawnSync",
        "execFileSync",
    }
)
_JS_REGEX_AFTER_WORDS = frozenset(
    {
        "return",
        "typeof",
        "instanceof",
        "in",
        "of",
        "new",
        "delete",
        "void",
        "throw",
        "case",
        "do",
        "else",
        "yield",
        "await",
    }
)
_JS_PUNCT = sorted(
    [
        ">>>=",
        "...",
        "===",
        "!==",
        "**=",
        "<<=",
        ">>=",
        ">>>",
        "&&=",
        "||=",
        "??=",
        "=>",
        "==",
        "!=",
        "<=",
        ">=",
        "&&",
        "||",
        "??",
        "?.",
        "++",
        "--",
        "+=",
        "-=",
        "*=",
        "/=",
        "%=",
        "&=",
        "|=",
        "^=",
        "**",
        "<<",
        ">>",
        "{",
        "}",
        "(",
        ")",
        "[",
        "]",
        ";",
        ",",
        "<",
        ">",
        "+",
        "-",
        "*",
        "/",
        "%",
        "&",
        "|",
        "^",
        "!",
        "~",
        "?",
        ":",
        "=",
        ".",
        "@",
    ],
    key=len,
    reverse=True,
)
_JS_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_JS_NUMBER = re.compile(
    r"(?:0[xXoObB][0-9a-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?)"
)
_JS_SAFE_SPEC = re.compile(r"\./[A-Za-z0-9_@+\-./]*")


@dataclass
class _Tok:
    kind: str  # ident | num | str | tmpl | regex | punct
    value: str
    escaped: bool = False  # a \x / \u / octal escape in a string or template


class JsVetError(Exception):
    pass


def _scan_string(code: str, i: int, quote: str) -> tuple[int, str, bool]:
    """From the opening quote at i: (index after the closing quote, value, escaped)."""
    j = i + 1
    out: list[str] = []
    escaped = False
    while j < len(code):
        c = code[j]
        if c == "\\":
            nxt = code[j + 1 : j + 2]
            if (
                nxt in ("x", "u")
                or (nxt.isdigit() and nxt != "0")
                or (nxt == "0" and code[j + 2 : j + 3].isdigit())
            ):
                escaped = True
            if nxt in ("\r", "\n"):
                j += 3 if code[j + 1 : j + 3] == "\r\n" else 2
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            j += 2
            continue
        if c == quote:
            return j + 1, "".join(out), escaped
        if c in "\r\n":
            raise JsVetError("a string runs over the end of a line")
        out.append(c)
        j += 1
    raise JsVetError("an unterminated string")


def _scan_regex(code: str, i: int) -> int:
    j = i + 1
    in_class = False
    while j < len(code):
        c = code[j]
        if c in "\r\n":
            raise JsVetError("an unterminated regular expression")
        if c == "\\":
            j += 2
            continue
        if c == "[":
            if in_class:  # nested classes mean different things with and without /v
                raise JsVetError("a '[' inside a regular-expression class")
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            j += 1
            while j < len(code) and code[j].isascii() and code[j].isalpha():
                j += 1
            return j
        j += 1
    raise JsVetError("an unterminated regular expression")


def tokenize_js(code: str) -> list[_Tok]:
    """Tokens of a JS / TS test, or JsVetError where the tokenizer could read
    the source differently from node (then the test is not postable)."""
    if " " in code or " " in code or "﻿" in code:
        raise JsVetError("a Unicode line/paragraph separator or BOM")
    if code.startswith("#!"):
        raise JsVetError("a hashbang line")
    toks: list[_Tok] = []
    # one entry per open template literal: brace depth inside its ${ }
    tmpl_stack: list[int] = []
    i = 0
    n = len(code)

    def regex_allowed() -> bool:
        if not toks:
            return True
        prev = toks[-1]
        if prev.kind == "ident":
            # `x.of / 2`: a word after `.` / `?.` is a property name, an operand
            if len(toks) >= 2 and _is_punct(toks[-2], ".", "?."):
                return False
            return prev.value in _JS_REGEX_AFTER_WORDS
        if prev.kind == "tmpl":
            return prev.value == "${"  # an expression starts; "`" ends a template
        if prev.kind in ("num", "str", "regex"):
            return False
        if prev.value == "]":
            return False
        if prev.value in (")", "}", "++", "--"):
            raise JsVetError(f"a '/' after '{prev.value}' (regex or division is ambiguous)")
        return True

    def scan_template(j: int) -> int:
        """j is just after ` or a closing } of ${...}; returns the index after
        the closing ` or after ${ (then the expression follows)."""
        escaped = False
        while j < n:
            c = code[j]
            if c == "\\":
                nxt = code[j + 1 : j + 2]
                if nxt in ("x", "u") or nxt.isdigit():
                    escaped = True
                j += 2
                continue
            if c == "`":
                toks.append(_Tok("tmpl", "`", escaped))
                return j + 1
            if c == "$" and code[j + 1 : j + 2] == "{":
                toks.append(_Tok("tmpl", "${", escaped))
                tmpl_stack.append(0)
                return j + 2
            j += 1
        raise JsVetError("an unterminated template literal")

    while i < n:
        c = code[i]
        if c in " \t\n\r\v\f":
            i += 1
            continue
        if c == "/" and code[i + 1 : i + 2] == "/":
            while i < n and code[i] not in "\r\n":
                i += 1
            continue
        if c == "/" and code[i + 1 : i + 2] == "*":
            end = code.find("*/", i + 2)
            if end < 0:
                raise JsVetError("an unterminated comment")
            i = end + 2
            continue
        if code.startswith("<!--", i) or code.startswith("-->", i):
            raise JsVetError("an HTML-style comment")
        if c in "'\"":
            i, value, escaped = _scan_string(code, i, c)
            toks.append(_Tok("str", value, escaped))
            continue
        if c == "`":
            i = scan_template(i + 1)
            continue
        if c == "}" and tmpl_stack:
            if tmpl_stack[-1] == 0:
                tmpl_stack.pop()
                i = scan_template(i + 1)
                continue
            tmpl_stack[-1] -= 1
        if c == "{" and tmpl_stack:
            tmpl_stack[-1] += 1
        if c == "/" and regex_allowed():
            j = _scan_regex(code, i)
            toks.append(_Tok("regex", code[i:j]))
            i = j
            continue
        if c == "\\":
            raise JsVetError("an escape sequence in an identifier")
        if c == "#":
            m = _JS_IDENT.match(code, i + 1)
            if not m:
                raise JsVetError("a stray '#'")
            toks.append(_Tok("ident", "#" + m.group()))
            i = m.end()
            continue
        m = _JS_IDENT.match(code, i)
        if m:
            if code[m.end() : m.end() + 1] == "\\" or (m.end() < n and not code[m.end()].isascii()):
                raise JsVetError("an escape or non-ASCII character in an identifier")
            toks.append(_Tok("ident", m.group()))
            i = m.end()
            continue
        if c.isdigit() or (c == "." and code[i + 1 : i + 2].isdigit()):
            m = _JS_NUMBER.match(code, i)
            if not m or not m.group():
                raise JsVetError("a malformed number")
            toks.append(_Tok("num", m.group()))
            i = m.end()
            continue
        for p in _JS_PUNCT:
            if code.startswith(p, i):
                toks.append(_Tok("punct", p))
                i += len(p)
                break
        else:
            if not c.isascii():
                raise JsVetError(f"a non-ASCII character outside strings ({c!r})")
            raise JsVetError(f"an unexpected character {c!r}")
    if tmpl_stack:
        raise JsVetError("an unterminated template literal")
    return toks


# --- the postable JS / TS grammar ------------------------------------------------

JS_TEST_SPEC = "node:test"
JS_ASSERT_SPECS = frozenset({"node:assert", "node:assert/strict"})
JS_TEST_FUNCS = frozenset({"test", "it"})
# free names a postable test may read besides its imports and its own
# `const` / `let` names: inert globals that cannot reach a process, a file, a
# module loader or the Function constructor without a refused property name
JS_ALLOWED_GLOBALS = frozenset(
    {
        "undefined",
        "NaN",
        "Infinity",
        "Number",
        "String",
        "Boolean",
        "BigInt",
        "Array",
        "Math",
        "JSON",
        "Map",
        "Set",
        "Date",
        "Error",
        "TypeError",
        "RangeError",
        "parseInt",
        "parseFloat",
        "isNaN",
    }
)
# keywords allowed inside a test body (everything else reserved is refused)
JS_BODY_KEYWORDS = frozenset(
    {
        "const",
        "let",
        "new",
        "typeof",
        "instanceof",
        "true",
        "false",
        "null",
        "await",
        "async",
        "return",
        "throw",
    }
)
JS_RESERVED = frozenset(
    {
        "break",
        "case",
        "catch",
        "class",
        "const",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "enum",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "new",
        "null",
        "return",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "var",
        "void",
        "while",
        "with",
        "yield",
        "let",
        "static",
        "implements",
        "interface",
        "package",
        "private",
        "protected",
        "public",
        "await",
        "async",
        "of",
        "get",
        "set",
        "as",
        "from",
        "type",
        "declare",
        "namespace",
        "module",
        "abstract",
        "readonly",
        "keyof",
        "satisfies",
        "infer",
        "is",
        "asserts",
        "unique",
        "accessor",
        "override",
        "arguments",
        "eval",
        "require",
    }
)
# tokens after which `{` starts an object literal (anywhere else it would be
# a block or ambiguous after automatic semicolon insertion: refused)
_JS_OBJ_AFTER = frozenset({"(", ",", "=", ":", "[", "?", "||", "&&", "??", "...", "!"})
_JS_OPERATOR_WORDS = frozenset(
    {
        "return",
        "typeof",
        "instanceof",
        "new",
        "await",
        "throw",
        "in",
        "of",
        "void",
        "delete",
        "case",
    }
)


class _JsRefused(Exception):
    pass


def _ends_expression(tok: _Tok | None, before: _Tok | None = None) -> bool:
    """True when tok can end an operand (so a following `[` reads a member).

    before: the token ahead of tok. A word after `.` / `?.` is a property name
    (`Array.of[k]`, `m.delete[k]`), so it ends an operand even when the same
    word is an operator elsewhere (`of`, `delete`, `in`, `typeof`, ...)."""
    if tok is None:
        return False
    if tok.kind == "ident":
        if _is_punct(before, ".", "?."):
            return True
        return tok.value not in _JS_OPERATOR_WORDS
    if tok.kind in ("num", "str", "regex", "tmpl"):
        return True
    return tok.value in (")", "]", "}", "?.")


def _is_punct(tok: _Tok | None, *values: str) -> bool:
    return tok is not None and tok.kind == "punct" and tok.value in values


def _js_name_ok(name: str) -> bool:
    return (
        bool(_JS_IDENT.fullmatch(name))
        and name not in JS_BANNED_IDENTS
        and name not in JS_RESERVED
        and not name.startswith("__")
    )


def _relative_spec_ok(tok: _Tok) -> bool:
    return (
        tok.kind == "str"
        and not tok.escaped
        and bool(_JS_SAFE_SPEC.fullmatch(tok.value))
        and ".." not in tok.value.split("/")
    )


@dataclass
class _JsCtx:
    kind: str  # block | obj | paren | bracket
    scope: set[str]


class _JsChecker:
    def __init__(self, toks: list[_Tok]) -> None:
        self.toks = toks
        self.pos = 0
        self.repo_names: set[str] = set()
        self.test_names: set[str] = set()
        self.has_assert = False

    # --- helpers ----------------------------------------------------------------

    def peek(self, offset: int = 0) -> _Tok | None:
        i = self.pos + offset
        return self.toks[i] if 0 <= i < len(self.toks) else None

    def take(self) -> _Tok:
        tok = self.peek()
        if tok is None:
            raise _JsRefused("the test ends early")
        self.pos += 1
        return tok

    def expect(self, value: str, kind: str = "punct") -> _Tok:
        tok = self.take()
        if tok.kind != kind or tok.value != value:
            raise _JsRefused(f"the test has {tok.value!r} where {value!r} was expected")
        return tok

    def is_(self, tok: _Tok | None, value: str, kind: str = "punct") -> bool:
        return tok is not None and tok.kind == kind and tok.value == value

    def bind(self, name: str, where: set[str]) -> None:
        if not _js_name_ok(name) or name in JS_ALLOWED_GLOBALS:
            raise _JsRefused(f"the test binds the name {name}")
        if name in self.repo_names or name in self.test_names or name == "assert":
            raise _JsRefused(f"the test binds {name} twice")
        where.add(name)

    # --- top level --------------------------------------------------------------

    def run(self) -> None:
        tests = 0
        while self.peek() is not None:
            tok = self.peek()
            assert tok is not None
            if self.is_(tok, ";"):
                self.pos += 1
            elif self.is_(tok, "import", "ident"):
                self.import_()
            elif tok.kind == "ident" and tok.value in self.test_names:
                self.test_call()
                tests += 1
            else:
                raise _JsRefused(
                    f"the test has {tok.value!r} at the top level "
                    "(only imports and test() / it() calls)"
                )
        if not tests:
            raise _JsRefused("the test has no test() / it() call")

    def import_(self) -> None:
        self.expect("import", "ident")
        tok = self.take()
        if self.is_(tok, "{"):
            names: list[str] = []
            while True:
                item = self.take()
                if self.is_(item, "}"):
                    break
                if item.kind != "ident":
                    raise _JsRefused("the test imports something other than plain names")
                names.append(item.value)
                sep = self.take()
                if self.is_(sep, "}"):
                    break
                if not self.is_(sep, ","):
                    raise _JsRefused("the test has an import form other than `{ a, b }`")
            self.expect("from", "ident")
            spec = self.take()
            if spec.kind == "str" and not spec.escaped and spec.value == JS_TEST_SPEC:
                for name in names:
                    if name not in JS_TEST_FUNCS:
                        raise _JsRefused(f"the test imports {name} from node:test")
                    self.test_names.add(name)
            elif _relative_spec_ok(spec):
                for name in names:
                    self.bind(name, self.repo_names)
            else:
                raise _JsRefused(f"the test imports {spec.value!r} (not on the allowlist)")
        elif tok.kind == "ident":
            self.expect("from", "ident")
            spec = self.take()
            ok_spec = spec.kind == "str" and not spec.escaped
            if ok_spec and spec.value == JS_TEST_SPEC and tok.value == "test":
                self.test_names.add("test")
            elif ok_spec and spec.value in JS_ASSERT_SPECS and tok.value == "assert":
                self.has_assert = True
            else:
                raise _JsRefused(
                    f"the test imports {tok.value} from {spec.value!r} "
                    "(only `import test from 'node:test'` / `import assert from 'node:assert'`)"
                )
        else:
            raise _JsRefused("the test has an import form other than `import { a } from './x'`")
        if self.is_(self.peek(), ";"):
            self.pos += 1

    def test_call(self) -> None:
        self.take()  # test / it
        self.expect("(")
        name = self.take()
        if not (name.kind == "str" or (name.kind == "tmpl" and name.value == "`")):
            raise _JsRefused("the first argument of test() is not a plain string")
        self.expect(",")
        if self.is_(self.peek(), "async", "ident"):
            self.pos += 1
        self.expect("(")
        if not self.is_(self.peek(), ")"):
            raise _JsRefused("the test function takes parameters")
        self.expect(")")
        self.expect("=>")
        # the body runs to the `)` that closes test(
        depth = 0
        start = self.pos
        while True:
            tok = self.take()
            if tok.kind == "punct" and tok.value in ("(", "[", "{"):
                depth += 1
            elif tok.kind == "punct" and tok.value in (")", "]", "}"):
                if depth == 0:
                    if tok.value != ")":
                        raise _JsRefused("the test has unbalanced brackets")
                    break
                depth -= 1
        end = self.pos - 1
        self.body(start - 1, end)  # from the `=>`: it opens the block body
        if self.is_(self.peek(), ";"):
            self.pos += 1

    # --- inside a test ----------------------------------------------------------

    def body(self, start: int, end: int) -> None:
        toks = self.toks
        if start + 1 >= end:
            raise _JsRefused("the test function is empty")
        stack: list[_JsCtx] = []
        skip: set[int] = set()  # property names and object keys (not references)
        block_body = _is_punct(toks[start + 1], "{")
        for k in range(start, end):
            tok = toks[k]
            prev = toks[k - 1]  # toks[start] is the `=>` after `()`: k - 2 >= 0
            nxt = toks[k + 1] if k + 1 < end else None
            top = stack[-1] if stack else None
            if (
                top is not None
                and top.kind == "obj"
                and _is_punct(prev, "{", ",")
                and tok.kind != "ident"
                and not _is_punct(tok, "...", "}")
            ):
                # an object key is a plain identifier: no quoted, numeric or [computed] key
                raise _JsRefused("the test uses a quoted, numeric or computed object key")
            if tok.kind == "tmpl":
                if tok.value == "${":
                    raise _JsRefused("the test uses a template literal with ${...}")
                continue
            if tok.kind in ("num", "regex"):
                continue
            if tok.kind == "str":
                if top is not None and top.kind == "obj" and _is_punct(prev, "{", ","):
                    raise _JsRefused("the test uses a quoted object key")
                continue
            if tok.kind == "ident":
                if k in skip:
                    continue
                if tok.value.startswith("#"):
                    raise _JsRefused("the test uses a private name")
                if top is not None and top.kind == "obj" and _is_punct(prev, "{", ","):
                    if self.is_(nxt, ":"):
                        if not _js_name_ok(tok.value) and tok.value not in JS_RESERVED:
                            raise _JsRefused(f"the test uses the object key {tok.value}")
                        if tok.value.startswith("__") or tok.value in JS_BANNED_IDENTS:
                            raise _JsRefused(f"the test uses the object key {tok.value}")
                        continue
                    if not (self.is_(nxt, ",") or self.is_(nxt, "}")):
                        raise _JsRefused("the test defines a method or accessor in an object")
                self.word(k, stack, end)
                if tok.value in ("const", "let") and nxt is not None:
                    skip.add(k + 1)
                continue
            # punctuation
            v = tok.value
            if v in (".", "?."):
                if nxt is None or nxt.kind != "ident" or nxt.value.startswith("#"):
                    raise _JsRefused("the test uses optional calls or computed members")
                prop = nxt.value
                if prop in JS_BANNED_IDENTS or prop.startswith("__"):
                    raise _JsRefused(f"the test uses .{prop}")
                skip.add(k + 1)
            elif v == "=>":
                if not (_is_punct(toks[k - 1], ")") and _is_punct(toks[k - 2], "(")):
                    raise _JsRefused("an arrow function in the test takes parameters")
                if _is_punct(nxt, "{"):
                    stack.append(_JsCtx("block", set()))
                    skip.add(k + 1)
            elif v == "{":
                if k in skip:
                    continue
                if (
                    prev.kind == "punct"
                    and prev.value in _JS_OBJ_AFTER
                    or (
                        prev.kind == "ident"
                        and prev.value in ("return", "await")
                        and not _is_punct(toks[k - 2], ".", "?.")
                    )
                ):
                    stack.append(_JsCtx("obj", set()))
                else:
                    raise _JsRefused("the test has a block or destructuring pattern here")
            elif v == "[":
                if _ends_expression(prev, toks[k - 2] if k >= 2 else None):
                    raise _JsRefused("the test uses computed member access (x[k]); use .at()")
                stack.append(_JsCtx("bracket", set()))
            elif v == "(":
                stack.append(_JsCtx("paren", set()))
            elif v in (")", "]", "}"):
                want = {")": "paren", "]": "bracket", "}": ("obj", "block")}[v]
                if top is None or top.kind not in want:
                    raise _JsRefused("the test has unbalanced brackets")
                stack.pop()
                if not stack and block_body and k != end - 1:
                    raise _JsRefused("the test has code after the test function's body")
            elif v == "," and not stack:
                raise _JsRefused("test() takes exactly a name and a function")
            elif v == "=":
                if _is_punct(prev, "}", "]"):
                    raise _JsRefused("the test uses a destructuring assignment")
            elif v in ("@", "#"):
                raise _JsRefused("the test uses a decorator")
        if stack:
            raise _JsRefused("the test has unbalanced brackets")

    def word(self, k: int, stack: list[_JsCtx], end: int) -> None:
        toks = self.toks
        tok = toks[k]
        name = tok.value
        nxt = toks[k + 1] if k + 1 < end else None
        top = stack[-1] if stack else None
        if name in ("const", "let"):
            if top is None or top.kind != "block":
                raise _JsRefused(f"`{name}` outside a block")
            if nxt is None or nxt.kind != "ident":
                raise _JsRefused("the test uses a destructuring declaration")
            after = toks[k + 2] if k + 2 < end else None
            if not self.is_(after, "="):
                raise _JsRefused(f"`{name} {nxt.value}` is not followed by `=`")
            self.bind(nxt.value, top.scope)
            return
        if name == "async":
            if not (
                self.is_(nxt, "(")
                and k + 3 < end
                and self.is_(toks[k + 2], ")")
                and self.is_(toks[k + 3], "=>")
            ):
                raise _JsRefused("`async` outside `async () =>`")
            return
        if name == "new":
            if nxt is None or nxt.kind != "ident":
                raise _JsRefused("`new` is not followed by a name")
            return
        if name in JS_BODY_KEYWORDS:
            return
        if name in JS_RESERVED or name in JS_BANNED_IDENTS or name.startswith("__"):
            raise _JsRefused(f"the test uses {name}")
        if name == "assert" and self.has_assert:
            return
        if name in self.repo_names or name in JS_ALLOWED_GLOBALS:
            return
        if any(name in ctx.scope for ctx in stack):
            return
        raise _JsRefused(f"the test uses {name} (not imported or declared)")


def vet_js_test(code: str) -> str:
    """'' when the test fits the postable JS / TS grammar, else why not."""
    try:
        toks = tokenize_js(code)
        _JsChecker(toks).run()
    except JsVetError as exc:
        return f"the test has {exc}"
    except _JsRefused as exc:
        return str(exc)
    return ""


def vet_test_code(
    code: str, language: str, *, repo_modules: RepoIndex | frozenset[str] = frozenset()
) -> str:
    """'' when the test fits the grammar, else why not. For JavaScript /
    TypeScript this is only an extra check for the dashboard view: JS / TS
    test code is never posted (ido.proof.stage)."""
    if language == "python":
        return vet_python_test(code, repo_modules)
    return vet_js_test(code)
