"""Where a fix changes code: only INSIDE function bodies may auto-merge.

docs/prodfix.md "Merge policy", gate `no_sensitive_constructs`. A fix that
changes a function's body changes what that function does when it runs.
A change at module level or class level (an assignment, a call, an import,
a decorator, a default argument, a class constant) runs at import time and
can change behaviour anywhere in the application, so it is PR only.

Python (verified on the syntax trees of the file before and after the fix):
  - both versions parse;
  - the "skeleton" of the module, every function body blanked out, is
    identical: no module-level or class-level statement, decorator,
    default argument, annotation, name or other signature part changed,
    and no function was added, removed or moved;
  - every changed line (difflib over the two versions, so comments count
    too) lies strictly inside a function: after its `def` line, at most at
    its last line, and not on a decorator;
  - no changed line carries a dangerous construct (DANGEROUS_PY), an import
    or a `global` / `nonlocal` statement; no dangerous-module alias
    (`o = os`), `getattr` on a module, or `open(..., "w")`;
  - no changed line stores or deletes an attribute / item of something
    that is not a local variable or `self` / `cls` (a monkeypatch);
  - no changed function has a `global` / `nonlocal` statement, or runs at
    import time (called at module / class level, a decorator, or reached
    from one through calls in the file).

JavaScript / TypeScript (no syntax tree): a conservative brace scanner that
understands strings, template literals, comments and regex literals. Every
changed line must be indented, and at EVERY character of the line the
scanner must be inside a brace that opens a function body (`=> {`, a
`function ...(...) {` or a method `name(...) {`, not `if` / `for` / `while`
/ `switch` / `catch` / `with`; a method head counts only directly inside a
class body or an object literal). An outermost function that top-level
code runs (an IIFE, `setup()`) does not count as inside. Anything it cannot
follow = PR only.

Other languages: no scope check exists, so they are PR only.

On top of the scope check, a text check runs on every added and removed
line in every language (DANGEROUS_TEXT): `__import__`, `importlib`, `exec`,
`eval`, `compile`, a `getattr` whose name is not a literal, `setattr`,
`os.environ`, `subprocess`, `socket`, `process.env`, `child_process`, ...
False blocks only cost a human click.
"""

from __future__ import annotations

import ast
import difflib
import re
from collections.abc import Iterable

PY_SUFFIXES = (".py",)
JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")

# --- dangerous constructs ------------------------------------------------------------

# DANGEROUS_PY: names whose appearance on a changed line refuses auto-merge
_DANGEROUS_NAMES = frozenset(
    {
        "__import__",
        "importlib",
        "exec",
        "eval",
        "compile",
        "setattr",
        "delattr",
        "subprocess",
        "socket",
        "globals",
        "vars",
        "__builtins__",
        "builtins",
        "ctypes",
        "breakpoint",
        "environ",
        "pickle",
        "marshal",
        "shutil",
        "__subclasses__",
        "__globals__",
    }
)
# attribute accesses (<module>.<attr>) that refuse auto-merge
_DANGEROUS_ATTRS = frozenset(
    {
        ("os", "environ"),
        ("os", "putenv"),
        ("os", "unsetenv"),
        ("os", "system"),
        ("os", "popen"),
        ("os", "execv"),
        ("os", "execve"),
        ("os", "execl"),
        ("os", "spawnl"),
        ("os", "fork"),
        ("os", "kill"),
        ("os", "open"),
        ("os", "remove"),
        ("os", "unlink"),
        ("os", "rmdir"),
        ("os", "removedirs"),
        ("os", "rename"),
        ("os", "replace"),
        ("os", "chmod"),
        ("os", "chown"),
        ("os", "symlink"),
        ("os", "truncate"),
        ("sys", "modules"),
        ("sys", "path"),
    }
)
_DANGEROUS_ATTR_NAMES = frozenset(
    {
        "environ",
        "putenv",
        "__dict__",
        "__globals__",
        "__code__",
        "__builtins__",
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__closure__",
        "write_text",
        "write_bytes",
    }
)
# a name bound to one of these modules (or to anything imported from them)
# is refused on a changed line, however it is spelled (`o = os; o.system()`)
_DANGEROUS_MODULES = frozenset(
    {"os", "subprocess", "socket", "pickle", "marshal", "ctypes", "shutil", "importlib"}
)
# os.path is the one safe part of os
_SAFE_SUBMODULES = frozenset({"os.path"})

# any language, on the raw text of a changed line
_LITERAL_NAME = r"""\s*(?:"[A-Za-z_]\w*"|'[A-Za-z_]\w*')\s*[,)]"""
DANGEROUS_TEXT: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("__import__", re.compile(r"__import__")),
    ("importlib", re.compile(r"\bimportlib\b")),
    # a method of the same name (re.compile, regex.exec) is not the builtin
    ("exec", re.compile(r"(?<![.\w$])exec(?:Sync|File|FileSync)?\s*\(")),
    ("eval", re.compile(r"\beval\b")),
    ("compile", re.compile(r"(?<![.\w$])compile\s*\(")),
    (
        "getattr with a non-literal name",
        re.compile(r"\bgetattr\s*\([^,()]*,(?!" + _LITERAL_NAME + ")"),
    ),
    ("setattr", re.compile(r"\b(?:set|del)attr\b")),
    (
        "os.environ",
        re.compile(r"\b(?:os\s*\.\s*(?:environ|putenv|unsetenv|system|popen)|environ)\b"),
    ),
    ("subprocess", re.compile(r"\bsubprocess\b")),
    ("socket", re.compile(r"\bsocket\b")),
    (
        "globals()",
        re.compile(r"\b(?:globals|vars)\s*\(|__builtins__|__globals__|__dict__|__subclasses__"),
    ),
    ("pickle / marshal", re.compile(r"\b(?:pickle|marshal|cPickle|dill)\b")),
    ("process.env", re.compile(r"\bprocess\s*\.\s*(?:env|exit|binding|dlopen)\b")),
    ("child_process", re.compile(r"child_process|\bspawn(?:Sync)?\s*\(")),
    ("new Function", re.compile(r"\bnew\s+Function\b|\bFunction\s*\(")),
    ("globalThis", re.compile(r"\bglobalThis\b|\bwindow\s*\[|\bglobal\s*\.")),
    (
        "prototype changes",
        re.compile(
            r"__proto__|\.prototype\b|Object\s*\.\s*(?:defineProperty|setPrototypeOf|assign)\b|\bReflect\s*\."
        ),
    ),
    ("dynamic import / require", re.compile(r"\b(?:require|import)\s*\(")),
)


def text_dangers(lines: Iterable[str]) -> set[str]:
    """Labels of DANGEROUS_TEXT patterns found on these lines."""
    found: set[str] = set()
    for line in lines:
        for label, pattern in DANGEROUS_TEXT:
            if pattern.search(line):
                found.add(label)
    return found


# --- changed line numbers ------------------------------------------------------------


def changed_line_numbers(before: str, after: str) -> tuple[set[int], set[int]]:
    """1-based numbers of the lines removed from `before` / added in `after`."""
    old, new = before.splitlines(), after.splitlines()
    removed: set[int] = set()
    added: set[int] = set()
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        removed.update(range(i1 + 1, i2 + 1))
        added.update(range(j1 + 1, j2 + 1))
    return removed, added


# --- Python --------------------------------------------------------------------------

_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
_BLANK = ast.Pass()


class _Blank(ast.NodeTransformer):
    """Replace every function body by `pass` (keeps name, args, decorators...)."""

    def _blank(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        node.body = [_BLANK]
        # decorators, defaults and annotations stay; nested bodies go with the body
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return self._blank(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return self._blank(node)


def _skeleton(tree: ast.Module) -> str:
    return ast.dump(_Blank().visit(tree), include_attributes=False)


def _body_spans(tree: ast.Module) -> list[tuple[int, int]]:
    """(first, last) line of every function's inside: after the `def` line
    (decorators are above it) up to its last line. Outermost functions
    only (a nested function is inside its parent's span anyway), but
    methods count: a class body is not a function."""
    spans: list[tuple[int, int]] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _FUNC):
                end = child.end_lineno or child.lineno
                spans.append((child.lineno + 1, end))
            else:
                walk(child)

    walk(tree)
    return spans


def _inside(line: int, spans: list[tuple[int, int]]) -> bool:
    return any(lo <= line <= hi for lo, hi in spans)


def _node_lines(node: ast.AST) -> range:
    lo = getattr(node, "lineno", None)
    if lo is None:
        return range(0)
    hi = getattr(node, "end_lineno", None) or lo
    return range(lo, hi + 1)


def _danger_label(node: ast.AST) -> str:
    """The DANGEROUS_PY label of one node, or ""."""
    if isinstance(node, ast.Import | ast.ImportFrom):
        return "an import"
    if isinstance(node, ast.Global | ast.Nonlocal):
        return "a global / nonlocal statement"
    if isinstance(node, ast.Name) and node.id in _DANGEROUS_NAMES:
        return node.id
    if isinstance(node, ast.Attribute):
        base = node.value.id if isinstance(node.value, ast.Name) else ""
        if (base, node.attr) in _DANGEROUS_ATTRS:
            return f"{base}.{node.attr}"
        if node.attr in _DANGEROUS_ATTR_NAMES:
            return f".{node.attr}"
        return _danger_label(node.value)  # importlib.util.x, os.environ.get
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and not (isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str))
    ):
        return "getattr with a non-literal name"
    return ""


def _py_dangers(tree: ast.Module, lines: set[int]) -> set[str]:
    """Dangerous nodes (and imports, global / nonlocal) on any of `lines`.
    A call to a dangerous callee counts on every line of the call, so a
    changed argument of an existing `eval(...)` is refused too."""
    found: set[str] = set()
    for node in ast.walk(tree):
        label = _danger_label(node)
        if not label and isinstance(node, ast.Call):
            label = _danger_label(node.func)
        if label and any(n in lines for n in _node_lines(node)):
            found.add(label)
    return found


# --- Python: what a changed function touches and who runs it -------------------------

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_TRUSTED_ROOTS = frozenset({"self", "cls"})
_WRITE_MODE = re.compile(r"[wax+]")


def _functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [node for node in ast.walk(tree) if isinstance(node, _FUNC)]


def _changed_functions(
    tree: ast.Module, lines: set[int]
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function (nested ones too) whose inside holds a changed line."""
    return [
        f
        for f in _functions(tree)
        if any(f.lineno < n <= (f.end_lineno or f.lineno) for n in lines)
    ]


def _own_nodes(func: ast.AST) -> Iterable[ast.AST]:
    """Nodes of this function's body, not descending into nested scopes."""
    todo: list[ast.AST] = list(func.body) if isinstance(func, _FUNC) else [func]
    while todo:
        node = todo.pop()
        yield node
        if isinstance(node, _SCOPES):
            # a nested def / class binds its name here; its decorators and
            # defaults run here; its body is another scope
            todo.extend(getattr(node, "decorator_list", []))
            if isinstance(node, (*_FUNC, ast.Lambda)):
                todo.extend(node.args.defaults)
                todo.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        todo.extend(ast.iter_child_nodes(node))


def _root_name(node: ast.expr) -> str | None:
    """`a` for a.b.c / a[1].b; None when the chain starts elsewhere (a call...)."""
    while isinstance(node, ast.Attribute | ast.Subscript | ast.Starred):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_alias_value(value: ast.expr) -> bool:
    """A value that is just another object's name (`x = mod.attr`)."""
    return isinstance(value, ast.Name | ast.Attribute)


def _local_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names that are this function's own fresh locals: its parameters and
    the names it binds, minus global / nonlocal names and minus names bound
    only as an alias of a non-local object (`s = requests.Session`)."""
    args = func.args
    params = {
        a.arg
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
        if a is not None
    }
    bound: set[str] = set()
    aliased: set[str] = set()
    declared: set[str] = set()
    for node in _own_nodes(func):
        if isinstance(node, ast.Global | ast.Nonlocal):
            declared.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            bound.add(node.id)
        elif isinstance(node, (*_FUNC, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if _is_alias_value(node.value):
                aliased.update(t.id for t in targets if isinstance(t, ast.Name))
    return (params | bound) - declared - (aliased - params)


def _outermost_functions(node: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Functions under `node` that are not inside another function (methods count)."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _FUNC):
            found.append(child)
        else:
            found.extend(_outermost_functions(child))
    return found


def _foreign_stores(tree: ast.Module, lines: set[int]) -> bool:
    """Does a changed line store or delete an attribute / item of something
    that is not a local variable (or self / cls) of its function?"""

    def visit(func: ast.FunctionDef | ast.AsyncFunctionDef, outer: frozenset[str]) -> bool:
        local = outer | _local_names(func)
        for node in _own_nodes(func):
            if isinstance(node, _FUNC):
                if visit(node, local):
                    return True
                continue
            if isinstance(node, ast.ClassDef):
                if any(visit(m, local) for m in _outermost_functions(node)):
                    return True
                continue
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            elif isinstance(node, ast.Delete):
                targets = node.targets
            elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
                targets = [node.target]
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                targets = [node.optional_vars]
            flat: list[ast.expr] = []
            while targets:
                t = targets.pop()
                if isinstance(t, ast.Tuple | ast.List):
                    targets.extend(t.elts)
                else:
                    flat.append(t)
            for t in flat:
                if not isinstance(t, ast.Attribute | ast.Subscript):
                    continue
                root = _root_name(t)
                if root in _TRUSTED_ROOTS or (root is not None and root in local):
                    continue
                where = t if isinstance(node, ast.comprehension | ast.withitem) else node
                span = _node_lines(where)
                if any(n in lines for n in span):
                    return True
        return False

    return any(visit(f, frozenset()) for f in _outermost_functions(tree))


def _declares_global(tree: ast.Module, lines: set[int]) -> bool:
    return any(
        isinstance(node, ast.Global | ast.Nonlocal)
        for f in _changed_functions(tree, lines)
        for node in ast.walk(f)
    )


def _called_names(nodes: Iterable[ast.AST]) -> set[str]:
    """Names these nodes call, reference or hand to a call (`f()`, `x.f()`,
    `run(f)`, `Thread(target=f)`, `h = f`), or use as a decorator / base class."""
    names: set[str] = set()

    def name_of(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Name):
            return expr.id
        if isinstance(expr, ast.Attribute):
            return expr.attr
        return None

    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            # a plain reference may be called later through an alias or a
            # registry (`handler = setup`, `HOOKS = {"x": setup}`)
            names.add(node.id)
        elif isinstance(node, ast.Call):
            for part in [node.func, *node.args, *(k.value for k in node.keywords)]:
                if isinstance(part, ast.Starred):
                    part = part.value
                name = name_of(part)
                if name:
                    names.add(name)
        elif isinstance(node, (*_FUNC, ast.ClassDef)):
            for deco in node.decorator_list:
                names.update(n for n in map(name_of, ast.walk(deco)) if n)
            if isinstance(node, ast.ClassDef):
                for base in [*node.bases, *(k.value for k in node.keywords)]:
                    names.update(n for n in map(name_of, ast.walk(base)) if n)
    return names


def _module_level_nodes(tree: ast.Module) -> list[ast.AST]:
    """Every node that runs at import time: everything except function
    bodies (decorators, defaults, annotations and class bodies do run)."""
    out: list[ast.AST] = []
    todo: list[ast.AST] = [tree]
    while todo:
        node = todo.pop()
        out.append(node)
        if isinstance(node, _FUNC):
            todo.extend(node.decorator_list)
            todo.extend(node.args.defaults)
            todo.extend(d for d in node.args.kw_defaults if d is not None)
            if node.returns is not None:
                todo.append(node.returns)
            continue
        todo.extend(ast.iter_child_nodes(node))
    return out


# run when their class is created, whoever calls it
_CLASS_CREATION_HOOKS = frozenset({"__init_subclass__", "__set_name__", "__prepare__"})


def _import_time_functions(tree: ast.Module) -> set[str]:
    """Names of functions that may run at import time, by name (a call at
    module or class level, a decorator anywhere, a callback handed to a
    module-level call), closed over the calls inside those functions. A
    class that runs counts with all its dunder methods."""
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for f in _functions(tree):
        by_name.setdefault(f.name, []).append(f)
    dunders: dict[str, set[str]] = {}
    for cls in ast.walk(tree):
        if isinstance(cls, ast.ClassDef):
            dunders[cls.name] = {
                f.name
                for f in cls.body
                if isinstance(f, _FUNC) and f.name.startswith("__") and f.name.endswith("__")
            }
    decorators = _called_names(n for n in ast.walk(tree) if isinstance(n, (*_FUNC, ast.ClassDef)))
    todo = _called_names(_module_level_nodes(tree)) | decorators | set(_CLASS_CREATION_HOOKS)
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo |= dunders.get(name, set())
        for f in by_name.get(name, []):
            todo |= _called_names(ast.walk(f))
    return seen


def _runs_at_import(tree: ast.Module, lines: set[int]) -> list[str]:
    running = _import_time_functions(tree)
    return sorted({f.name for f in _changed_functions(tree, lines) if f.name in running})


def _dangerous_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """(names bound to a dangerous module or to something imported from
    one, names bound by any import). `import os` binds `os` to os;
    `import os as o`, `from os import system`, `o = os` bind aliases."""
    dangerous: set[str] = set()
    imported: set[str] = set()

    def is_dangerous(module: str) -> bool:
        return module.split(".")[0] in _DANGEROUS_MODULES and module not in _SAFE_SUBMODULES

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imported.add(bound)
                target = alias.name if alias.asname else alias.name.split(".")[0]
                if is_dangerous(target):
                    dangerous.add(bound)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                imported.add(bound)
                if node.module and is_dangerous(f"{node.module}.{alias.name}"):
                    dangerous.add(bound)
    changed = True
    while changed:  # `o = os`, `p = o.popen`: aliases of aliases
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr) and node.value:
                if not _is_alias_value(node.value):
                    continue
                root = _root_name(node.value)
                if root not in dangerous:
                    continue
                dotted = ast.unparse(node.value)
                if dotted in _SAFE_SUBMODULES:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id not in dangerous:
                        dangerous.add(t.id)
                        changed = True
    return dangerous, imported


def _alias_dangers(tree: ast.Module, lines: set[int]) -> set[str]:
    """Dangerous-module aliases, getattr on a module object and open() with
    a write mode, on the changed lines."""
    dangerous, imported = _dangerous_bindings(tree)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    found: set[str] = set()
    for node in ast.walk(tree):
        if not any(n in lines for n in _node_lines(node)):
            continue
        if isinstance(node, ast.Name) and node.id in dangerous:
            parent = parents.get(node)
            plain_os_attr = (
                node.id == "os" and isinstance(parent, ast.Attribute) and parent.value is node
            )
            if not plain_os_attr:
                found.add(f"a dangerous module ({node.id}) used through a name or alias")
        if isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Name)
                and func.id == "getattr"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in imported
            ):
                found.add("getattr on a module object")
            if _opens_for_writing(node):
                found.add("open() with a write mode")
    return found


def _opens_for_writing(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "open":
        index = 1
    elif isinstance(func, ast.Attribute) and func.attr == "open":
        # io.open(file, mode) / codecs.open(file, mode); path.open(mode)
        plain = isinstance(func.value, ast.Name) and func.value.id in {"io", "codecs", "os"}
        index = 1 if plain else 0
    else:
        return False
    mode: ast.expr | None = call.args[index] if len(call.args) > index else None
    for kw in call.keywords:
        if kw.arg == "mode" or kw.arg is None:
            mode = kw.value
    if mode is None:
        return False  # default "r"
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return bool(_WRITE_MODE.search(mode.value))
    return True  # a mode it cannot read: unsure, PR only


def python_scope_problems(before: str, after: str) -> list[str]:
    """Why this Python change is not confined to function bodies, or []."""
    try:
        old, new = ast.parse(before), ast.parse(after)
    except (SyntaxError, ValueError):
        return ["the file does not parse before or after the fix"]
    problems: set[str] = set()
    removed, added = changed_line_numbers(before, after)
    if not removed and not added:
        return []
    old_spans, new_spans = _body_spans(old), _body_spans(new)
    old_text, new_text = before.splitlines(), after.splitlines()
    # a blank line changes nothing; a comment line does count (coding cookie)
    outside = [n for n in removed if old_text[n - 1].strip() and not _inside(n, old_spans)] + [
        n for n in added if new_text[n - 1].strip() and not _inside(n, new_spans)
    ]
    if outside:
        problems.add("the fix changes a line outside every function body (module or class level)")
    # dangers are looked up on the ORIGINAL trees (the skeleton blanks bodies)
    for label in sorted(_py_dangers(old, removed) | _py_dangers(new, added)):
        problems.add(f"the fix changes a line with {label}")
    for label in sorted(_alias_dangers(old, removed) | _alias_dangers(new, added)):
        problems.add(f"the fix changes a line with {label}")
    if _foreign_stores(old, removed) or _foreign_stores(new, added):
        problems.add(
            "the fix stores or deletes an attribute or item of something that is not a "
            "local variable or self / cls (a module, class or global object)"
        )
    if _declares_global(old, removed) or _declares_global(new, added):
        problems.add("the fix changes a function that has a global / nonlocal statement")
    for name in sorted(set(_runs_at_import(old, removed)) | set(_runs_at_import(new, added))):
        problems.add(
            f"the fix changes {name}(), which runs at import time (called at module or "
            "class level, used as a decorator, or reached from one)"
        )
    # fresh trees: the skeleton blanks function bodies in place
    if _skeleton(ast.parse(before)) != _skeleton(ast.parse(after)):
        problems.add(
            "the fix changes something outside the function bodies (a signature, decorator, "
            "default argument, or module / class level statement)"
        )
    return sorted(problems)


# --- JavaScript / TypeScript ---------------------------------------------------------

_CONTROL_WORDS = frozenset({"if", "for", "while", "switch", "catch", "with", "return", "typeof"})
_RET = r"(?:\s*:\s*[\w.<>\[\]|&, ?]+)?\s*"
# the three heads that open a function body; anything else is a plain block
_ARROW_HEAD = re.compile(r"=>\s*$")
_FUNCTION_HEAD = re.compile(
    r"\bfunction\b\s*\*?\s*[\w$]*\s*(?:<[^<>]*>)?\s*\([^()]*\)" + _RET + "$"
)
_METHOD_HEAD = re.compile(
    r"^(?:(?:static|async|get|set|public|private|protected|readonly|override)\s+|\*\s*)*"
    r"(?P<name>[\w$]+)\s*(?:<[^<>]*>)?\s*\([^()]*\)" + _RET + "$"
)


_CLASS_HEAD = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\b"
    r"|(?:[=(,:?]|\breturn)\s*class\b"
)
# a "{" after one of these opens an object literal, not a block
_OBJECT_HEAD = re.compile(r"(?:[=(,:\[?]|&&|\|\||\?\?|\breturn|\bexport\s+default)$")
_NAME_ARROW = re.compile(r"([\w$]+)\s*[:=]\s*(?:async\s+)?(?:\([^()]*\)|[\w$]+)" + _RET + r"=>\s*$")
_NAME_FUNCTION = re.compile(r"(?:([\w$]+)\s*[:=]\s*(?:async\s+)?)?\bfunction\b\s*\*?\s*([\w$]*)")


def _last_item(head: str) -> str:
    """The text after the last comma outside brackets (an object member)."""
    depth = 0
    for k in range(len(head) - 1, -1, -1):
        c = head[k]
        if c in ")]>":
            depth += 1
        elif c in "([<":
            depth -= 1
        elif c == "," and depth == 0:
            return head[k + 1 :].strip()
    return head


def _brace_kind(head: str, parent: str) -> tuple[str, str]:
    """What a "{" opens, given the code before it and the enclosing brace
    kind: ("f", name) function body, ("c", "") class body, ("o", "")
    object literal, ("b", "") anything else. A method header `name(...) {`
    opens a function only DIRECTLY inside a class body or an object
    literal; elsewhere (`setup()\n{` at top level) it is a plain block."""
    if _ARROW_HEAD.search(head) or _FUNCTION_HEAD.search(head):
        m = _NAME_ARROW.search(head)
        if m:
            return "f", m.group(1)
        f = _NAME_FUNCTION.search(head)
        return "f", (f.group(2) or f.group(1) or "") if f else ""
    if parent in ("c", "o"):
        m = _METHOD_HEAD.match(_last_item(head) if parent == "o" else head)
        if m is not None and m.group("name") not in _CONTROL_WORDS:
            return "f", m.group("name")
    if _CLASS_HEAD.search(head):
        return "c", ""
    if _OBJECT_HEAD.search(head):
        return "o", ""
    return "b", ""


_REGEX_PREV = set("(,=:[!&|?{};+-*%<>~^") | {""}
_REGEX_KEYWORDS = ("return", "typeof", "case", "do", "else", "in", "of", "void", "yield", "await")


class _Unscannable(ValueError):
    pass


# after the "}" of a function body: `})(`, `}(`, `}).call(`, `}.apply(` = run now
_IIFE_TAIL = re.compile(r"\s*\)?\s*(?:\(|\.\s*(?:call|apply)\b)")


def _called_at_top(
    source: str, name: str, lo: int, hi: int, words: list[tuple[str, int, int, int, str]]
) -> bool:
    """Is the outermost function `name` (header at source[lo:hi]) run by
    top-level code: `name(`, `name.call(`, `` name` ``, `new name`, or handed
    straight to a top-level call (`setTimeout(name, 0)`)?"""
    for k, (word, start, end, parens, prev) in enumerate(words):
        if word != name or lo <= start < hi:
            continue
        rest = source[end:].lstrip()
        if rest[:1] in ("(", "`") or re.match(r"\.\s*(?:call|apply|bind)\b", rest):
            return True
        if k and words[k - 1][0] == "new" and words[k - 1][2] <= start:
            return True
        if parens > 0 and prev in ("(", ",") and rest[:1] in (",", ")"):
            return True
    return False


def _js_function_lines(source: str) -> tuple[list[bool], set[int]]:
    """Per line (0-based): is EVERY character of it inside a function body
    that does not run at load time? Also returns the 0-based lines of
    outermost functions that top-level code runs (an IIFE, `setup()`).

    Raises _Unscannable for anything the scanner does not follow (an
    unterminated string / comment / template, unbalanced braces)."""
    lines = source.split("\n")
    inside = [True] * len(lines)
    stack: list[str] = []  # "f" function body, "b" other brace, "t" template ${ }
    segment = ""  # code since the last ; { } (classifies the next "{")
    seg_start = 0  # where `segment` starts in the source
    # outermost function bodies: [name, header start, header end, first line]
    frames: list[tuple[str, int, int, int]] = []
    open_frame: tuple[str, int, int, int] | None = None
    tainted: list[tuple[int, int]] = []  # (first, last) line of IIFE bodies
    top_words: list[tuple[str, int, int, int, str]] = []  # word, start, end, parens, prev
    parens = 0  # ( depth outside every function body
    called: list[tuple[tuple[str, int, int, int], int]] = []  # named frames, last line
    prev = ""  # last significant character (regex vs division)
    prev_word = ""
    i, n, line = 0, len(source), 0

    def mark() -> None:
        if "f" not in stack:
            inside[line] = False

    def skip_template(start: int) -> int:
        """From after a backtick; returns the index after the closing one,
        or the index of a `${` (pushed as "t")."""
        j = start
        nonlocal line
        while j < n:
            c = source[j]
            if c == "\\":
                if j + 1 < n and source[j + 1] == "\n":
                    line += 1
                j += 2
                continue
            if c == "\n":
                line += 1
                mark()
            if c == "`":
                return j + 1
            if c == "$" and j + 1 < n and source[j + 1] == "{":
                stack.append("t")
                return j + 2
            j += 1
        raise _Unscannable("unterminated template literal")

    mark()
    while i < n:
        c = source[i]
        if c == "\n":
            line += 1
            mark()
            segment += " "
            i += 1
            continue
        if c in " \t\r":
            segment += " "
            i += 1
            continue
        mark()
        two = source[i : i + 2]
        if two == "//":
            j = source.find("\n", i)
            i = n if j < 0 else j
            continue
        if two == "/*":
            j = source.find("*/", i + 2)
            if j < 0:
                raise _Unscannable("unterminated comment")
            for _ in range(source.count("\n", i, j)):
                line += 1
                mark()
            i = j + 2
            continue
        if c in "'\"":
            j = i + 1
            while j < n and source[j] != c:
                if source[j] == "\n":
                    raise _Unscannable("newline in a string")
                j += 2 if source[j] == "\\" else 1
            if j >= n:
                raise _Unscannable("unterminated string")
            segment += "s"
            prev, prev_word = "s", ""
            i = j + 1
            continue
        if c == "`":
            i = skip_template(i + 1)
            segment += "s"
            prev, prev_word = "s", ""
            continue
        if c == "/" and (prev in _REGEX_PREV or prev_word in _REGEX_KEYWORDS):
            j, in_class = i + 1, False
            while j < n:
                d = source[j]
                if d == "\n":
                    raise _Unscannable("newline in a regex literal")
                if d == "\\":
                    j += 2
                    continue
                if d == "[":
                    in_class = True
                elif d == "]":
                    in_class = False
                elif d == "/" and not in_class:
                    break
                j += 1
            if j >= n:
                raise _Unscannable("unterminated regex literal")
            j += 1
            while j < n and (source[j].isalnum()):
                j += 1
            segment += "r"
            prev, prev_word = "r", ""
            i = j
            continue
        if c == "{":
            kind, name = _brace_kind(segment.strip(), stack[-1] if stack else "")
            if kind == "f" and "f" not in stack:
                open_frame = (name, seg_start, i, line)
            stack.append(kind)
            segment, prev, prev_word, seg_start = "", "{", "", i + 1
            i += 1
            continue
        if c == "}":
            if not stack:
                raise _Unscannable("unbalanced braces")
            top = stack.pop()
            mark()
            if top == "t":
                i = skip_template(i + 1)
                segment += "s"
                prev, prev_word = "s", ""
                continue
            if top == "f" and "f" not in stack and open_frame is not None:
                frames.append(open_frame)
                if _IIFE_TAIL.match(source, i + 1):
                    tainted.append((open_frame[3], line))
                else:
                    called.append((open_frame, line))
                open_frame = None
            segment, prev, prev_word, seg_start = "", "}", "", i + 1
            i += 1
            continue
        if c == ";":
            segment, prev, prev_word, seg_start = "", ";", "", i + 1
            i += 1
            continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            word = source[i:j]
            if "f" not in stack:
                top_words.append((word, i, j, parens, prev))
            segment += word
            prev, prev_word = "a", word
            i = j
            continue
        if "f" not in stack:
            parens += (c == "(") - (c == ")")
        segment += c
        prev, prev_word = c, ""
        i += 1
    if stack:
        raise _Unscannable("unbalanced braces")
    for (name, lo, hi, first), last in called:
        if name and _called_at_top(source, name, lo, hi, top_words):
            tainted.append((first, last))
    at_load: set[int] = set()
    for first, last in tainted:
        for k in range(first, last + 1):
            inside[k] = False
            at_load.add(k)
    return inside, at_load


def js_scope_problems(before: str, after: str) -> list[str]:
    """Why this JS / TS change is not confined to function bodies, or []."""
    removed, added = changed_line_numbers(before, after)
    if not removed and not added:
        return []
    try:
        (old_in, old_load), (new_in, new_load) = (
            _js_function_lines(before),
            _js_function_lines(after),
        )
    except _Unscannable as exc:
        return [f"the file could not be scanned for function scope ({exc})"]
    old_lines, new_lines = before.split("\n"), after.split("\n")
    problems: set[str] = set()
    for numbers, flags, load, text in (
        (removed, old_in, old_load, old_lines),
        (added, new_in, new_load, new_lines),
    ):
        for num in numbers:
            body = text[num - 1]
            if not body.strip():
                continue
            if num - 1 in load:
                problems.add(
                    "the fix changes a function that top-level code runs at load time "
                    "(an IIFE, or called / handed to a call at top level)"
                )
                continue
            if body[:1] not in (" ", "\t") or not flags[num - 1]:
                problems.add(
                    "the fix changes a line outside every function body (module or class level)"
                )
    return sorted(problems)


# --- entry point ---------------------------------------------------------------------


def scope_problems(path: str, before: str | None, after: str | None) -> list[str]:
    """Why the change from `before` to `after` of `path` is not confined to
    function bodies (module doc), or [] when it is."""
    low = path.lower()
    if before is None or after is None:
        return ["the file before and after the fix was not available to check"]
    removed, added = changed_line_numbers(before, after)
    old_lines, new_lines = before.splitlines(), after.splitlines()
    changed = [old_lines[k - 1] for k in removed] + [new_lines[k - 1] for k in added]
    problems = {f"the fix changes a line with {label}" for label in text_dangers(changed)}
    if low.endswith(PY_SUFFIXES):
        problems.update(python_scope_problems(before, after))
    elif low.endswith(JS_SUFFIXES):
        problems.update(js_scope_problems(before, after))
    else:
        problems.add("the fix is in a language Ido cannot check for function scope (PR only)")
    return sorted(problems)
