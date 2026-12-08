"""Bind a regression test's failure to the production crash site.

A test that raises the production exception type from SOME repository frame
proves little: it can pass a bad literal into any repository function, or
call a helper such as tests/factories.py. The failure reproduces the
production error only when the exception came out of the same place the
production one did:

- the innermost REPOSITORY frame of the test's exception (Python: the
  innermost frame inside the repository copy; JavaScript: V8 lists the
  innermost frame first, and the first frame that is not runtime-internal
  must be a repository file) is not the test, not a file under a test /
  fixture directory (TEST_TREE_DIRS) and not named like a test;
- it is in the production crash frame's file, in a function of the same
  name;
- Python: it is the production crash frame EXACTLY: the same line once the
  production line is mapped to the fix base (the test runs on the fix base).
  A raise elsewhere in the same function does not count;
- after the fix, its line and the production crash line both lie inside
  that one function's range (for JavaScript this range is the whole check:
  a JavaScript fix is never auto-merged, the binding only labels its PR).
  Lines are mapped through the changes first: deployed sha -> fix base
  (when they differ) -> fixed file (when the fix changed the crash file; a
  changed line maps to the start of its replacement).

Anything that cannot be decided (no production frame, a frame that does not
map, a function whose range cannot be found) is a `problem`: not reproduced,
so PR only. JavaScript function ranges come from a small brace matcher
(function declarations, methods, `name = function / (...) => {`), so
expression-bodied arrows and functions built at runtime cannot be bound.
"""

from __future__ import annotations

import ast
import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ido.prodfix.policy import fix_target_problem
from ido.proof.runners import StackFrame

_LIBRARY_DIRS = frozenset({"node_modules", "site-packages", "dist-packages", ".venv", "venv"})
_UNNAMED = frozenset({"", "<module>", "<anonymous>", "<lambda>", "anonymous"})


@dataclass(frozen=True)
class CrashSite:
    """The production crash frame (crash site first), mapped to the repository."""

    path: str  # repository-relative
    line: int  # at the deployed sha
    function: str
    content: str  # the file at the deployed sha

    def label(self) -> str:
        return f"{self.path}:{self.line} in {self.function}"


@dataclass(frozen=True)
class Binding:
    ok: bool
    where: str = ""  # repo path:line in function of the test's raise site
    problem: str = ""


def normal_function(name: str) -> str:
    """`Cart.total`, `Object.total`, `async total`, `new Cart` -> the bare name."""
    name = name.strip()
    for prefix in ("async ", "new "):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    name = name.split(" [as ", 1)[0]
    return name.rsplit(".", 1)[-1].strip()


def is_repo_code(rel: str) -> bool:
    """A repository source file: not a test, test data or a library copy."""
    parts = PurePosixPath(rel).parts
    if not parts or any(p in _LIBRARY_DIRS for p in parts):
        return False
    return fix_target_problem(rel) is None


def _rel_inside(file: str, top: str) -> str | None:
    if not os.path.isabs(file):
        return None
    real = os.path.realpath(file)
    if not real.startswith(top + os.sep):
        return None
    return os.path.relpath(real, top)


def innermost_repo_frame(
    stack: list[StackFrame], root: Path, test_path: str, *, javascript: bool
) -> tuple[StackFrame, str] | str:
    """(frame, repo-relative path) of the frame the exception came out of, or why not.

    `stack` is innermost first. The test file must be further out (the test
    called into the repository)."""
    top = os.path.realpath(root)
    test_rel = os.path.normpath(test_path)
    for i, frame in enumerate(stack):
        if not os.path.isabs(frame.file):
            continue  # node:internal/..., native: runtime-internal
        rel = _rel_inside(frame.file, top)
        if rel is None:
            if javascript:
                return f"the innermost frame {frame.file} is not a repository file"
            continue  # python: the standard library, site-packages
        if rel == test_rel:
            return "the exception was raised in the test itself"
        if not is_repo_code(rel):
            return f"the innermost repository frame {rel} is test or library code"
        outer = [_rel_inside(f.file, top) for f in stack[i + 1 :]]
        if test_rel not in outer:
            return "the test file is not on the stack below the raise site"
        return frame, rel
    return "no repository frame on the exception's stack"


def map_line(old: str, new: str, line: int) -> int | None:
    """Where 1-based `line` of `old` is in `new`; a changed line maps to the
    start of its replacement (a deleted one to the line before the gap)."""
    if old == new:
        return line
    a, b = old.splitlines(), new.splitlines()
    if not 1 <= line <= max(len(a), 1):
        return None
    i = line - 1
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    # the opcode that covers line i itself wins; an insertion right before
    # it (a guard added just above the crash line) only stands in when no
    # other opcode covers i (the line past the end of `old`)
    for tag, i1, i2, j1, j2 in ops:
        if i1 <= i < i2:
            if tag == "equal":
                return j1 + (i - i1) + 1
            if j2 > j1:
                return j1 + 1
            return max(j1, 1)
    for _tag, i1, i2, j1, _j2 in ops:
        if i1 == i2 == i:
            return j1 + 1
    return None


def _strict_map(old: str, new: str, line: int) -> int | None:
    """Like map_line, but a line the change rewrote does not map (None)."""
    if old == new:
        return line
    a, b = old.splitlines(), new.splitlines()
    i = line - 1
    for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if i1 <= i < i2:
            return j1 + (i - i1) + 1 if tag == "equal" else None
    return None


def python_function_range(source: str, function: str, line: int) -> tuple[int, int] | None:
    """(first, last) line of the innermost def named `function` containing `line`."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    best: tuple[int, int] | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == function:
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = node.end_lineno or node.lineno
            if start <= line <= end and (best is None or end - start < best[1] - best[0]):
                best = (start, end)
    return best


def _js_decl(function: str) -> re.Pattern[str]:
    n = re.escape(function)
    return re.compile(
        rf"(?:\bfunction\s*\*?\s*{n}\s*\("  # function name(
        rf"|\b{n}\s*[:=]\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[\w$]+\s*=>)"  # name = ...
        rf"|^\s*(?:(?:static|async|get|set|public|private|protected)\s+)*\*?\s*{n}\s*\((?=[^;]*$))"
    )


def _close_brace(text: str, start: int) -> int | None:
    """Offset of the brace closing the first `{` at or after `start`,
    skipping strings, template literals and comments.

    None (no range: PR only) for an expression-bodied arrow and for any
    other `/` outside strings and comments: a regex literal can hold quotes
    and braces, and telling one from a division needs a real parser."""
    depth, i, n, opened = 0, start, len(text), False
    while i < n:
        c = text[i]
        if c in "\"'`":
            i += 1
            while i < n and text[i] != c:
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 1
        elif c == "/":
            return None  # a regex literal or a division: cannot tell, refuse
        elif c == "{":
            depth, opened = depth + 1, True
        elif c == "}":
            depth -= 1
            if opened and depth == 0:
                return i
        elif c == ";" and not opened:
            return None  # an expression-bodied arrow: no braces to match
        i += 1
    return None


def js_function_range(source: str, function: str, line: int) -> tuple[int, int] | None:
    """(first, last) line of the innermost braced function named `function`
    containing `line` (a heuristic: see the module doc)."""
    decl = _js_decl(function)
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for text in lines:
        offsets.append(offsets[-1] + len(text))
    best: tuple[int, int] | None = None
    for idx, text in enumerate(lines):
        m = decl.search(text)
        if not m:
            continue
        close = _close_brace(source, offsets[idx] + m.end())
        if close is None:
            continue
        end = source.count("\n", 0, close) + 1
        start = idx + 1
        if start <= line <= end and (best is None or end - start < best[1] - best[0]):
            best = (start, end)
    return best


def function_range(path: str, source: str, function: str, line: int) -> tuple[int, int] | None:
    if path.endswith(".py"):
        return python_function_range(source, function, line)
    return js_function_range(source, function, line)


def bind(
    stack: list[StackFrame],
    *,
    root: Path,
    test_path: str,
    crash: CrashSite | None,
    fix_path: str,
    fixed_content: str,
) -> Binding:
    """Did the exception on `stack` (the run in `root`, the unfixed tree)
    come out of the production crash site? See the module doc."""
    if crash is None or not crash.path or crash.line <= 0:
        return Binding(False, problem="no production crash frame maps to the repository")
    want = normal_function(crash.function)
    if want in _UNNAMED:
        return Binding(
            False, problem=f"the production crash frame names no function ({crash.label()})"
        )
    javascript = not test_path.endswith(".py")
    found = innermost_repo_frame(stack, root, test_path, javascript=javascript)
    if isinstance(found, str):
        return Binding(False, problem=found)
    frame, rel = found
    where = f"{rel}:{frame.line} in {frame.function or '?'}"
    if rel != crash.path:
        return Binding(False, where, f"raised in {rel}, the production crash is in {crash.path}")
    got = normal_function(frame.function)
    if got != want:
        return Binding(
            False, where, f"raised in function {got or '?'}, the production crash is in {want}"
        )
    try:
        base = (Path(root) / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return Binding(False, where, f"{rel} is unreadable at the fix base")
    # the production line, deployed sha -> fix base: a line changed since does not map
    prod_line = _strict_map(crash.content, base, crash.line)
    if prod_line is None:
        return Binding(False, where, "the production crash line does not map to the fix base")
    if not javascript and frame.line != prod_line:
        # Python: the exact crash frame or nothing. A raise elsewhere in the
        # same function is another failure, even of the same type
        return Binding(
            False,
            where,
            f"raised at line {frame.line}, the production crash is at line {prod_line} "
            f"of {want} (both at the fix base): not the crash line",
        )
    fixed = fixed_content if rel == fix_path else base
    prod_after = map_line(base, fixed, prod_line)
    test_after = map_line(base, fixed, frame.line)
    if prod_after is None or test_after is None:
        return Binding(False, where, "the crash line does not map through the fix")
    span = function_range(rel, fixed, want, prod_after)
    if span is None:
        return Binding(
            False, where, f"function {want} around the crash line not found after the fix"
        )
    if not span[0] <= test_after <= span[1]:
        return Binding(
            False,
            where,
            f"raised at line {frame.line}, outside {want} "
            f"(lines {span[0]}-{span[1]} after the fix)",
        )
    return Binding(True, where)
