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
    or a `global` / `nonlocal` statement.

JavaScript / TypeScript (no syntax tree): a conservative brace scanner that
understands strings, template literals, comments and regex literals. Every
changed line must be indented, and at EVERY character of the line the
scanner must be inside a brace that opens a function body (`=> {`, a
`function ...(...) {` or a method `name(...) {`, not `if` / `for` / `while`
/ `switch` / `catch` / `with`). Anything it cannot follow = PR only.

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
        ("sys", "modules"),
        ("sys", "path"),
    }
)
_DANGEROUS_ATTR_NAMES = frozenset({"environ", "putenv", "__dict__", "__globals__", "__code__"})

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
    ("globals()", re.compile(r"\b(?:globals|vars)\s*\(|__builtins__|__globals__|__dict__")),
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


def _opens_function(head: str) -> bool:
    if _ARROW_HEAD.search(head) or _FUNCTION_HEAD.search(head):
        return True
    m = _METHOD_HEAD.match(head)
    return m is not None and m.group("name") not in _CONTROL_WORDS


_REGEX_PREV = set("(,=:[!&|?{};+-*%<>~^") | {""}
_REGEX_KEYWORDS = ("return", "typeof", "case", "do", "else", "in", "of", "void", "yield", "await")


class _Unscannable(ValueError):
    pass


def _js_function_lines(source: str) -> list[bool]:
    """Per line (0-based): is EVERY character of it inside a function body?

    Raises _Unscannable for anything the scanner does not follow (an
    unterminated string / comment / template, unbalanced braces)."""
    lines = source.split("\n")
    inside = [True] * len(lines)
    stack: list[str] = []  # "f" function body, "b" other brace, "t" template ${ }
    segment = ""  # code since the last ; { } (classifies the next "{")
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
            stack.append("f" if _opens_function(segment.strip()) else "b")
            segment, prev, prev_word = "", "{", ""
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
            segment, prev, prev_word = "", "}", ""
            i += 1
            continue
        if c == ";":
            segment, prev, prev_word = "", ";", ""
            i += 1
            continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            word = source[i:j]
            segment += word
            prev, prev_word = "a", word
            i = j
            continue
        segment += c
        prev, prev_word = c, ""
        i += 1
    if stack:
        raise _Unscannable("unbalanced braces")
    return inside


def js_scope_problems(before: str, after: str) -> list[str]:
    """Why this JS / TS change is not confined to function bodies, or []."""
    removed, added = changed_line_numbers(before, after)
    if not removed and not added:
        return []
    try:
        old_in, new_in = _js_function_lines(before), _js_function_lines(after)
    except _Unscannable as exc:
        return [f"the file could not be scanned for function scope ({exc})"]
    old_lines, new_lines = before.split("\n"), after.split("\n")
    problems: set[str] = set()
    for numbers, flags, text in ((removed, old_in, old_lines), (added, new_in, new_lines)):
        for num in numbers:
            body = text[num - 1]
            if not body.strip():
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
