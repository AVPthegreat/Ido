"""Which lines of a migration sit in the framework's *reverse* function.

A drop inside the reverse step of a migration (Alembic `downgrade`, Knex /
Rails `down`, the Django function passed as `reverse_code`) undoes the
forward step and is not a data-loss bug. Rules with
`skip_scopes: migration_reverse` skip those lines, and only those.

A function counts as reverse-only when its name is referenced NOWHERE in the
file except its own definition and the framework's reverse slot (review
round 5). Any other reference (a call, an alias, `for f in (downgrade,)`,
`functools.partial(f)`, `sys.modules[...].downgrade`, `exports.up =
exports.down`, a Rails `up` that calls `down`) or any rebinding of the
forward name (`upgrade = ...`, a second `exports.up`) means "not reverse":
the drop may run forward, so it is scanned.

- never by name substring or pattern: a Django forward function called
  `reverse_legacy`, `backwards` or `rollback` is scanned (review round 4);
- Python is resolved by AST: Alembic needs exactly one module-level
  `upgrade` *and* `downgrade`, neither decorated nor rebound; Django needs
  the function passed as the second argument or `reverse_code=` of
  `RunPython` and named nowhere else;
- JS/TS (Knex, Sequelize) and Ruby (Rails) need `up` and `down` each named
  on one line only (comments ignored), the `down` line being the header of
  the reverse function;
- anything unparsable, ambiguous or unknown means "not reverse", so the
  line is scanned.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import codeview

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
_WORD_UP = re.compile(r"\bup\b")
_WORD_DOWN = re.compile(r"\bdown\b")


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
        if not _JS_UP.search(text):
            return NONE
        return _by_header(path, text, _JS_DOWN)
    if path.endswith(".rb"):
        if not (_RB_UP.search(text) and _RB_MIGRATION.search(text)):
            return NONE
        return _by_header(path, text, _RB_DOWN)
    return NONE


def _by_header(path: str, text: str, header: re.Pattern[str]) -> ReverseScopes:
    """JS/TS and Ruby: every `down` in the code sits on one line, the
    reverse function's header, and every `up` on one other line (a named
    function expression, `exports.down = async function down(knex)`,
    repeats the name on its header). `down` is counted with comments blanked
    but strings kept (`exports["down"]`, `send(:down)`, `alias_method :up,
    :down` all count); `up` with strings blanked too."""
    if len(text) > MAX_AST_CHARS:
        return NONE
    down_lines = _lines_with(_WORD_DOWN, codeview.strip(text, path, comments_only=True))
    up_lines = _lines_with(_WORD_UP, codeview.strip(text, path))
    if len(down_lines) != 1 or len(up_lines) != 1 or down_lines == up_lines:
        return NONE
    line = text.splitlines()[next(iter(down_lines))]
    if header.match(line) is None:
        return NONE
    return ReverseScopes(header=header, names=("down",))


def _lines_with(word: re.Pattern[str], text: str) -> set[int]:
    """0-based numbers of the lines of `text` where `word` occurs."""
    return {text.count("\n", 0, m.start()) for m in word.finditer(text)}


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
    refs = _references(tree)
    reverse: set[str] = set()
    # Alembic: one module-level upgrade() and downgrade(), `downgrade` named
    # nowhere else, `upgrade` never rebound (no `upgrade = downgrade`)
    if (
        len(defs.get("upgrade", ())) == 1
        and len(defs.get("downgrade", ())) == 1
        and not refs.get("upgrade")
        and not refs.get("downgrade")
    ):
        reverse.add("downgrade")
    # Django: RunPython(forward, reverse) / RunPython(code=..., reverse_code=...)
    slots: dict[str, list[ast.Name]] = {}
    for sub in ast.walk(tree):
        if not isinstance(sub, ast.Call) or not _is_run_python(sub.func):
            continue
        rev = sub.args[1] if len(sub.args) > 1 else _kw(sub, "reverse_code")
        if isinstance(rev, ast.Name):
            slots.setdefault(rev.id, []).append(rev)
    for name, nodes in slots.items():
        slot_ids = {id(n) for n in nodes}
        others = [r for r in refs.get(name, []) if id(r) not in slot_ids]
        if not others:
            reverse.add(name)
    # a decorated function, or a name defined twice, is ambiguous
    reverse = {
        name
        for name in reverse
        if len(defs.get(name, ())) == 1 and not defs[name][0].decorator_list
    }
    lines: set[int] = set()
    for name in reverse:
        fn = defs[name][0]
        lines.update(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1))
    return ReverseScopes(lines=frozenset(lines), names=tuple(sorted(reverse)))


def _references(tree: ast.AST) -> dict[str, list[ast.AST]]:
    """Every node that names something, by name: a load or store of a bare
    name, an attribute (`mod.downgrade`), a string equal to a name
    (`getattr(m, "downgrade")`), an import, a parameter, a global or nonlocal
    statement and a nested (not module-level) def or class. Module-level
    defs are left out: they are the definitions themselves."""
    top = {id(n) for n in getattr(tree, "body", [])}
    out: dict[str, list[ast.AST]] = {}
    for node, name in _named(tree, top):
        out.setdefault(name, []).append(node)
    return out


def _named(tree: ast.AST, top: set[int]) -> Iterator[tuple[ast.AST, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node, node.id
        elif isinstance(node, ast.Attribute):
            yield node, node.attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node, node.value
        elif isinstance(node, ast.alias):
            yield node, node.asname or node.name.rsplit(".", 1)[-1]
        elif isinstance(node, ast.arg):
            yield node, node.arg
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for n in node.names:
                yield node, n
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and id(node) not in top
        ):
            yield node, node.name


def _is_run_python(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "RunPython"
    return isinstance(func, ast.Attribute) and func.attr == "RunPython"


def _kw(node: ast.Call, name: str) -> ast.expr | None:
    for kw in node.keywords:
        if kw.arg == name:
            return kw.value
    return None
