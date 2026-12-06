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
import re
import sys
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

    def __init__(self, func: ast.FunctionDef, repo_names: set[str], uses_pytest: bool) -> None:
        self.func = func
        self.repo_names = repo_names
        self.uses_pytest = uses_pytest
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
        protected = self.repo_names | {"pytest"}
        # pass 1: every name the test binds (statements and comprehensions)
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
                _check_local_name(node.id, protected)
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
                if item.optional_vars is not None:
                    if not isinstance(item.optional_vars, ast.Name):
                        raise _PyRefused("`with pytest.raises(...) as` binds a plain name only")
                    self.raises_names.add(item.optional_vars.id)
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
        if name in self.repo_names or name in self.locals:
            return
        if name in PY_ALLOWED_BUILTINS or name in PY_EXCEPTION_NAMES:
            if isinstance(owner, ast.Attribute) and owner.value is node:
                raise _PyRefused(f"the test uses an attribute of the builtin {name}")
            return
        raise _PyRefused(f"the test uses {name} (not imported from the repository or allowed)")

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


def _vet_python(code: str, repo_modules: frozenset[str]) -> None:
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

    repo_names: set[str] = set()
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
                bound = alias.asname or alias.name.split(".", 1)[0]
                repo_names.add(bound)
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
                repo_names.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.FunctionDef):
            if not stmt.name.startswith("test_"):
                raise _PyRefused(f"the test defines {stmt.name} (only test_* functions)")
            tests.append(stmt)
        else:
            raise _PyRefused(f"the test has a top-level {type(stmt).__name__}")
    clash = repo_names & (PY_BUILTIN_NAMES | {"pytest"})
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
    if repo_names & set(names):
        raise _PyRefused("a test function shadows an import")
    for func in tests:
        _PyTestChecker(func, repo_names, uses_pytest).run()


def vet_python_test(code: str, repo_modules: frozenset[str] = frozenset()) -> str:
    """'' when the test fits the postable grammar, else why not."""
    try:
        _vet_python(code, repo_modules)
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


def _ends_expression(tok: _Tok | None) -> bool:
    """True when tok can end an operand (so a following `[` reads a member)."""
    if tok is None:
        return False
    if tok.kind == "ident":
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
                    or (prev.kind == "ident" and prev.value in ("return", "await"))
                ):
                    stack.append(_JsCtx("obj", set()))
                else:
                    raise _JsRefused("the test has a block or destructuring pattern here")
            elif v == "[":
                if _ends_expression(prev):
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


def vet_test_code(code: str, language: str, *, repo_modules: frozenset[str] = frozenset()) -> str:
    """'' when the test may be posted, else why not."""
    if language == "python":
        return vet_python_test(code, repo_modules)
    return vet_js_test(code)
