"""Which proof tests Ido may POST: an allowlist over the parsed test.

A proven finding's test is shown in the PR comment for maintainers to run
on their own machines, and the model that wrote it read PR content (prompt
injection). A denylist of dangerous calls can never be complete, so a test
is postable only when every import, name and attribute it uses is on a
short allowlist:

python  the parsed syntax tree (ast). Imports: the repository's own modules
        and pytest, unittest, math, decimal, fractions, datetime, json, re,
        collections, itertools, functools, dataclasses, typing, enum,
        string. Refused: coding cookies, a BOM, non-ASCII identifiers, star
        and relative imports, any dunder name or attribute, attributes that
        start with "_", the reflective / evaluating / file builtins
        (getattr, eval, open, ...), pytest / unittest helpers that import
        or look up by string (importorskip, mock.patch, unittest.main, the
        request / monkeypatch / tmp_path fixtures), a module object used as
        a value (`p = pytest`), and attribute names of risky modules (os,
        subprocess, ...) so `mypkg.os.system` is refused too.
js / ts a strict tokenizer (no JS parser is a dependency). Imports: node:test,
        node:assert(/strict), assert(/strict) and plain relative paths
        ("./...", no ".."). Refused: dynamic import(), import.meta,
        require of anything but one plain allowed string, escapes in
        identifiers or module names, process, globalThis, Function,
        constructor, eval, Reflect, module / exports, computed member access
        with anything but a plain literal (`o[k]`), regex / division
        ambiguities and HTML comments the tokenizer could read differently
        from node.

A refused test is NOT dropped: it still runs in the sandbox (the sandbox is
the security boundary), but its code is never posted; the comment shows the
failure output only and points to the dashboard.

Residual risk (also in docs/proof.md): the repository's own code is
importable, and a module the PR adds may itself re-export a dangerous
callable (`from mypkg import run_shell`). That is why the comment still
says "Review the test before running it".
"""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

# --- python ----------------------------------------------------------------------

PY_ALLOWED_MODULES = frozenset(
    {
        "pytest",
        "unittest",
        "math",
        "decimal",
        "fractions",
        "datetime",
        "json",
        "re",
        "collections",
        "collections.abc",
        "itertools",
        "functools",
        "dataclasses",
        "typing",
        "enum",
        "string",
    }
)
# modules whose attributes are allowlisted one by one (they can import or
# call things by name: pytest.importorskip, unittest.main, ...)
PY_MODULE_ATTRS: dict[str, frozenset[str]] = {
    "pytest": frozenset(
        {
            "raises",
            "mark",
            "approx",
            "fixture",
            "param",
            "skip",
            "fail",
            "xfail",
            "warns",
            "deprecated_call",
        }
    ),
    "unittest": frozenset(
        {
            "TestCase",
            "IsolatedAsyncioTestCase",
            "skip",
            "skipIf",
            "skipUnless",
            "expectedFailure",
            "SkipTest",
        }
    ),
}
PY_BANNED_NAMES = frozenset(
    {
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "eval",
        "exec",
        "compile",
        "open",
        "importlib",
        "breakpoint",
        "input",
        "help",
        "memoryview",
        "exit",
        "quit",
    }
)
# attribute names refused on ANY object: what reaches a process, a file, the
# environment or a lookup by string, and the names of modules that do
PY_BANNED_ATTRS = frozenset(
    {
        # pytest / unittest / typing / dataclasses / string by-name lookups
        "importorskip",
        "getfixturevalue",
        "mock",
        "patch",
        "TestLoader",
        "defaultTestLoader",
        "loadTestsFromName",
        "loadTestsFromNames",
        "get_type_hints",
        "ForwardRef",
        "evaluate_forward_ref",
        "make_dataclass",
        "Formatter",
        "get_field",
        "get_value",
        "vformat",
        "pluginmanager",
        "load_module",
        "exec_module",
        "modules",
        # processes, signals, environment, file system
        "system",
        "popen",
        "Popen",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "spawnl",
        "spawnv",
        "spawnve",
        "spawnvp",
        "posix_spawn",
        "posix_spawnp",
        "fork",
        "forkpty",
        "kill",
        "killpg",
        "execl",
        "execle",
        "execlp",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "environ",
        "environb",
        "getenv",
        "putenv",
        "unsetenv",
        "chmod",
        "chown",
        "unlink",
        "rmdir",
        "rmtree",
        "symlink",
        "chdir",
        "read_text",
        "read_bytes",
        "write_text",
        "write_bytes",
        "home",
        "expanduser",
        "mkdir",
        "makedirs",
        "fdopen",
        "create_subprocess_shell",
        "create_subprocess_exec",
        "resolve_name",
        "methodcaller",
        "attrgetter",
        # risky modules reached through another module (`mypkg.os.system`)
        "os",
        "sys",
        "subprocess",
        "socket",
        "shutil",
        "pathlib",
        "io",
        "ctypes",
        "builtins",
        "posix",
        "nt",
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
        "selectors",
        "pydoc",
        "shelve",
        "sqlite3",
        "concurrent",
        "logging",
        "requests",
        "httpx",
    }
)
# fixtures a test function may take besides its parametrize names and the
# fixtures it defines itself (request / monkeypatch / tmp_path are out)
PY_OK_FIXTURES = frozenset({"capsys", "caplog", "recwarn", "self", "cls"})
# packages in the proof interpreter (site-packages comes before the repo on
# sys.path): a repository module with one of these names is not the repo's
PY_RUNNER_PACKAGES = frozenset(
    {"pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "exceptiongroup", "tomli"}
)

_COOKIE = re.compile(r"^[ \t\f]*#.*?coding[:=]", re.MULTILINE)
_DUNDER_TEXT = re.compile(r"__[A-Za-z]\w*__")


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


def _module_ok(name: str, repo_modules: frozenset[str]) -> bool:
    if name in PY_ALLOWED_MODULES:
        return True
    top = name.split(".", 1)[0]
    return top in repo_modules and all(
        part.isidentifier() and not part.startswith("_") for part in name.split(".")
    )


def _bad_name(name: str) -> str:
    if name.startswith("__") or name.endswith("__"):
        return f"the dunder name {name}"
    if name in PY_BANNED_NAMES:
        return name
    return ""


def _bad_attr(attr: str) -> str:
    if attr.startswith("_"):
        return f".{attr}"
    if attr in PY_BANNED_ATTRS:
        return f".{attr}"
    return ""


def _parametrize_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    out: set[str] = set()
    for dec in func.decorator_list:
        if not isinstance(dec, ast.Call) or not dec.args:
            continue
        fn = dec.func
        if isinstance(fn, ast.Attribute) and fn.attr == "parametrize":
            first = dec.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                out.update(p.strip() for p in first.value.split(",") if p.strip())
            elif isinstance(first, ast.List | ast.Tuple):
                out.update(
                    e.value
                    for e in first.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                )
    return out


def _is_fixture(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in func.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr == "fixture":
            return True
        if isinstance(target, ast.Name) and target.id == "fixture":
            return True
    return False


def vet_python_test(code: str, repo_modules: frozenset[str] = frozenset()) -> str:
    """'' when the test only uses allowlisted imports, names and attributes."""
    if "﻿" in code:
        return "the test contains a byte-order mark"
    head = "\n".join(code.splitlines()[:2])
    if _COOKIE.search(head):
        return "the test declares a source encoding (coding cookie)"
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"the test is not valid Python: {exc.msg} (line {exc.lineno})"
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type == tokenize.NAME and not tok.string.isascii():
                return f"the test uses a non-ASCII identifier ({tok.string!r})"
    except (tokenize.TokenError, SyntaxError):
        return "the test could not be tokenized"

    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    fixtures = {
        n.name
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and _is_fixture(n)
    }
    aliases: dict[str, str] = {}  # local name -> allowlisted stdlib/pytest module
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _module_ok(alias.name, repo_modules):
                    return f"the test imports {alias.name} (not on the allowlist)"
                if alias.name in PY_ALLOWED_MODULES:
                    aliases[(alias.asname or alias.name).split(".")[0]] = alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                return "the test uses a relative import"
            if not _module_ok(mod, repo_modules):
                return f"the test imports from {mod} (not on the allowlist)"
            allowed = PY_MODULE_ATTRS.get(mod)
            for alias in node.names:
                if alias.name == "*":
                    return f"the test uses a star import from {mod}"
                problem = _bad_attr(alias.name) or _bad_name(alias.name)
                if problem:
                    return f"the test imports {problem.lstrip('.')} from {mod}"
                if allowed is not None and alias.name not in allowed:
                    return f"the test imports {alias.name} from {mod} (not on the allowlist)"

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            problem = _bad_name(node.id)
            if problem:
                return f"the test uses {problem}"
            if node.id in aliases:
                owner = parents.get(node)
                if not (isinstance(owner, ast.Attribute) and owner.value is node):
                    return f"the test uses the module {node.id} as a value"
                allowed = PY_MODULE_ATTRS.get(aliases[node.id])
                if allowed is not None and owner.attr not in allowed:
                    return f"the test uses {node.id}.{owner.attr} (not on the allowlist)"
        elif isinstance(node, ast.Attribute):
            problem = _bad_attr(node.attr)
            if problem:
                return f"the test uses {problem}"
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name.startswith("test") or node.name in fixtures:
                ok = PY_OK_FIXTURES | fixtures | _parametrize_names(node)
                for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                    if arg.arg not in ok:
                        return f"the test takes the fixture {arg.arg} (not on the allowlist)"
                if node.args.vararg or node.args.kwarg:
                    return "a test function takes *args / **kwargs"
        elif isinstance(node, ast.arg | ast.keyword):
            name = node.arg if isinstance(node, ast.arg) else (node.arg or "")
            if name.startswith("__"):
                return f"the test uses the dunder name {name}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _DUNDER_TEXT.search(node.value):
                return "a string in the test names a dunder attribute"
        elif isinstance(node, ast.Global | ast.Nonlocal):
            for name in node.names:
                if _bad_name(name):
                    return f"the test uses {name}"
    return ""


# --- javascript / typescript -----------------------------------------------------

JS_ALLOWED_SPECIFIERS = frozenset(
    {"node:test", "node:assert", "node:assert/strict", "assert", "assert/strict"}
)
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


def _spec_ok(tok: _Tok) -> bool:
    if tok.kind != "str" or tok.escaped:
        return False
    value = tok.value
    if value in JS_ALLOWED_SPECIFIERS:
        return True
    return bool(_JS_SAFE_SPEC.fullmatch(value)) and ".." not in value.split("/")


def _name_ok(value: str) -> bool:
    return value not in JS_BANNED_IDENTS and not value.startswith("__")


def vet_js_test(code: str) -> str:
    """'' when the test only uses allowlisted imports and plain member access."""
    try:
        toks = tokenize_js(code)
    except JsVetError as exc:
        return f"the test has {exc}"
    brackets: list[str] = []
    for k, tok in enumerate(toks):
        prev = toks[k - 1] if k else None
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        if tok.kind == "ident":
            name = tok.value.lstrip("#")
            if not _name_ok(name):
                return f"the test uses {name}"
            if name == "import":
                if nxt is None or nxt.value in ("(", "."):
                    return "the test uses a dynamic import() or import.meta"
                if not (nxt.kind in ("ident", "str") or nxt.value in ("{", "*")):
                    return "the test has an unexpected import form"
            if name == "require":
                if prev is not None and prev.value in (".", "?."):
                    return "the test uses .require"
                window = toks[k + 1 : k + 4]
                if (
                    len(window) < 3
                    or window[0].value != "("
                    or window[2].value != ")"
                    or not _spec_ok(window[1])
                ):
                    return "the test uses require() with something but one allowed module"
        elif tok.kind == "str" and prev is not None and prev.value in ("from", "import"):
            if not _spec_ok(tok):
                return f"the test imports {tok.value!r} (not on the allowlist)"
        elif tok.kind == "punct":
            if tok.value in ("(", "[", "{"):
                if tok.value == "[" and _computed_access(prev, brackets):
                    inner = toks[k + 1 : k + 3]
                    if not (
                        len(inner) == 2
                        and inner[1].value == "]"
                        and (
                            inner[0].kind == "num"
                            or (
                                inner[0].kind == "str"
                                and not inner[0].escaped
                                and _name_ok(inner[0].value)
                            )
                        )
                    ):
                        return "the test uses computed member access with a non-literal key"
                brackets.append(tok.value)
            elif tok.value in (")", "]", "}") and brackets:
                brackets.pop()
    return ""


def _computed_access(prev: _Tok | None, brackets: list[str]) -> bool:
    """`[` that reads a member (x[k], f()[k], a?.[k]) or is a computed key."""
    if prev is None:
        return False
    if prev.kind == "ident":
        return prev.value not in _JS_REGEX_AFTER_WORDS and prev.value not in (
            "let",
            "const",
            "var",
        )
    if prev.kind in ("num", "str", "regex") or (prev.kind == "tmpl" and prev.value == "`"):
        return True
    if prev.value in (")", "]", "}", "?."):
        return True
    # { [k]: v } / class { [k]() {} }: a computed key
    return prev.value in ("{", ",", ";") and bool(brackets) and brackets[-1] == "{"


def vet_test_code(code: str, language: str, *, repo_modules: frozenset[str] = frozenset()) -> str:
    """'' when the test may be posted, else why not."""
    if language == "python":
        return vet_python_test(code, repo_modules)
    return vet_js_test(code)
