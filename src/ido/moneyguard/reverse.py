"""Which lines of a migration sit in the framework's *reverse* function.

A drop inside the reverse step of a migration (Alembic `downgrade`, Knex /
Rails `down`, the Django function passed as `reverse_code`) undoes the
forward step and is not a data-loss bug. Rules with
`skip_scopes: migration_reverse` skip those lines, and only those:

- never by name substring or pattern: a Django forward function called
  `reverse_legacy`, `backwards` or `rollback` is scanned (review round 4);
- Python is resolved by AST: Alembic needs a module-level `upgrade` *and*
  `downgrade`; Django needs the function passed as the second argument or
  `reverse_code=` of `RunPython`, and not also passed (or called) as code
  that runs forward;
- JS/TS (Knex, Sequelize) and Ruby (Rails) need a top-level `down` next to
  an `up` in the same file;
- anything unparsable, ambiguous or unknown means "not reverse", so the
  line is scanned.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

# Python files above this size are not parsed (the guard's own file cap is
# larger); unknown means "not reverse", so the lines are scanned
MAX_AST_CHARS = 512_000

_JS_EXT = re.compile(r"\.(js|jsx|ts|mjs|cjs|mts|cts)$")
_JS_UP = re.compile(
    r"^(?:exports\.up\s*=|module\.exports\.up\s*=|export\s+(?:async\s+)?function\s+up\s*\("
    r"|export\s+const\s+up\s*=|\s{1,8}(?:async\s+)?up\s*(?::|\())",
    re.M,
)
# the header of a top-level reverse function (exports.down / export function
# down / `down:` or `async down(` one level inside module.exports or a class)
_JS_DOWN = re.compile(
    r"^(?:exports\.down\s*=|export\s+(?:async\s+)?function\s+down\s*\(|export\s+const\s+down\s*="
    r"|\s{1,8}(?:async\s+)?down\s*(?::|\())"
)
_RB_UP = re.compile(r"^\s*def\s+up\b", re.M)
_RB_MIGRATION = re.compile(r"<\s*ActiveRecord::Migration\b")
_RB_DOWN = re.compile(r"^\s{0,8}def\s+down\b")


@dataclass(frozen=True)
class ReverseScopes:
    """Reverse-step lines of one file (1-based, Python) or the header
    patterns that open one (JS/TS, Ruby)."""

    lines: frozenset[int] = frozenset()
    header: re.Pattern[str] | None = None
    names: tuple[str, ...] = field(default=())

    def covers(self, n: int, scope_header: str | None) -> bool:
        """Line `n` is in a reverse step. `scope_header`: the text of the
        line that opens the enclosing function (None when unknown)."""
        if n in self.lines:
            return True
        return (
            self.header is not None
            and scope_header is not None
            and self.header.match(scope_header) is not None
        )


NONE = ReverseScopes()


def reverse_scopes(path: str, text: str) -> ReverseScopes:
    """The reverse steps of the migration at `path` (see the module doc)."""
    if path.endswith(".py"):
        return _python(text)
    if _JS_EXT.search(path):
        return ReverseScopes(header=_JS_DOWN, names=("down",)) if _JS_UP.search(text) else NONE
    if path.endswith(".rb"):
        if _RB_UP.search(text) and _RB_MIGRATION.search(text):
            return ReverseScopes(header=_RB_DOWN, names=("down",))
        return NONE
    return NONE


def _python(text: str) -> ReverseScopes:
    if len(text) > MAX_AST_CHARS:
        return NONE
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return NONE
    defs: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(node.name, []).append(node)
    reverse: set[str] = set()
    # Alembic: module-level upgrade() and downgrade()
    if "upgrade" in defs and "downgrade" in defs:
        reverse.add("downgrade")
    # Django: RunPython(forward, reverse) / RunPython(code=..., reverse_code=...)
    forward: set[str] = set()
    called: set[str] = set()
    for sub in ast.walk(tree):
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Name):
            called.add(sub.func.id)
        if not _is_run_python(sub.func):
            continue
        fwd = sub.args[0] if sub.args else _kw(sub, "code")
        rev = sub.args[1] if len(sub.args) > 1 else _kw(sub, "reverse_code")
        if isinstance(fwd, ast.Name):
            forward.add(fwd.id)
        if isinstance(rev, ast.Name):
            reverse.add(rev.id)
    # a function that also runs forward (passed as code, or called by other
    # code) is not only a reverse step; a name defined twice is ambiguous
    reverse = {
        name
        for name in reverse
        if name not in forward and name not in called and len(defs.get(name, ())) == 1
    }
    lines: set[int] = set()
    for name in reverse:
        fn = defs[name][0]
        start = min([fn.lineno, *(d.lineno for d in fn.decorator_list)])
        lines.update(range(start, (fn.end_lineno or fn.lineno) + 1))
    return ReverseScopes(lines=frozenset(lines), names=tuple(sorted(reverse)))


def _is_run_python(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "RunPython"
    return isinstance(func, ast.Attribute) and func.attr == "RunPython"


def _kw(node: ast.Call, name: str) -> ast.expr | None:
    for kw in node.keywords:
        if kw.arg == name:
            return kw.value
    return None
