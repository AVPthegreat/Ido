"""Tables and columns a PR creates itself (review of PR #41).

Dropping, renaming, retyping or tightening a table or column that the same PR
creates loses no data: it never reached production. The guard collects what
the PR's migrations create on their added lines and `excused()` drops the
migration hits on those objects.

Creations inside a rollback function (`downgrade`, `down`, ...) or a
`*.down.sql` file do not count: a downgrade that re-creates the dropped column
is exactly what a data-losing upgrade looks like.

Every regex here is linear (bounded gaps, no nested unbounded quantifiers) and
only reads one statement at a time (`rules.MAX_STATEMENT_CHARS` at most).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from .rules import UNKNOWN_SCOPE, Hit, enclosing_scope, is_comment, statement

_ROLLBACK_SCOPE = re.compile(r"^(downgrade|down|backwards|rollback|revert|reverse\w*)$", re.I)
_DOWN_FILE = re.compile(r"(^|[/._-])down\.sql$", re.I)

_Q = r"[\"'`]"
_NAME = r"[\"'`]?(?:\w{1,64}[\"'`]?\.[\"'`]?)?(\w{1,64})[\"'`]?"  # optional schema prefix

# statements that create a table: group 1 is the table
_CREATE_TABLE = re.compile(
    rf"\bop\.create_table\s*\(\s*{_Q}(\w{{1,64}}){_Q}"
    rf"|\bmigrations\.CreateModel\s*\(\s*(?:name\s*=\s*)?{_Q}(\w{{1,64}}){_Q}"
    rf"|\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_NAME}"
    rf"|\.createTable(?:IfNotExists)?\s*\(\s*{_Q}(\w{{1,64}}){_Q}"
    rf"|\bcreate_table\s*\(?\s*[:\"'](\w{{1,64}})",
    re.I,
)
# statements that add a column: (table, column)
_ADD_COLUMN = re.compile(
    rf"\bop\.add_column\s*\(\s*{_Q}(\w{{1,64}}){_Q}\s*,\s*(?:sa\.)?Column\s*\(\s*{_Q}(\w{{1,64}}){_Q}"
    rf"|\bmigrations\.AddField\s*\(\s*model_name\s*=\s*{_Q}(\w{{1,64}}){_Q}\s*,\s*name\s*=\s*{_Q}(\w{{1,64}}){_Q}"
    rf"|\bALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?{_NAME}\s+ADD\s+(?:COLUMN\s+)?"
    rf"(?:IF\s+NOT\s+EXISTS\s+)?[\"'`]?(\w{{1,64}})"
    rf"|\badd_column\s*\(?\s*:(\w{{1,64}})\s*,\s*:(\w{{1,64}})",
    re.I,
)

# the object a migration hit touches: (table, column or None)
_TARGETS: tuple[re.Pattern[str], ...] = (
    # Alembic: op.drop_column("t", "c"), op.alter_column("t", "c"), op.drop_table("t"),
    # op.add_column("t", sa.Column(...)), op.rename_table("t", ...)
    re.compile(rf"\bop\.\w{{1,40}}\s*\(\s*{_Q}(\w{{1,64}}){_Q}(?:\s*,\s*{_Q}(\w{{1,64}}){_Q})?"),
    # Django: RemoveField(model_name="m", name="f"), RenameField(model_name, old_name=)
    re.compile(
        rf"\bmodel_name\s*=\s*{_Q}(\w{{1,64}}){_Q}\s*,\s*(?:old_)?name\s*=\s*{_Q}(\w{{1,64}}){_Q}"
    ),
    re.compile(
        rf"\bmigrations\.(?:DeleteModel|RenameModel)\s*\(\s*(?:\w{{1,20}}\s*=\s*)?{_Q}(\w{{1,64}}){_Q}()"
    ),
    # SQL: ALTER TABLE t DROP|ALTER|RENAME COLUMN c / ALTER TABLE t ADD c ... / DROP TABLE t
    re.compile(
        rf"\bALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?{_NAME}\s+"
        rf"(?:(?:DROP|ALTER|RENAME|MODIFY|CHANGE)\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?[\"'`]?(\w{{1,64}})"
        rf"|ADD\b|RENAME\s+TO\b)()",
        re.I,
    ),
    re.compile(
        rf"\b(?:DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?|TRUNCATE\s+(?:TABLE\s+)?|DELETE\s+FROM\s+){_NAME}()",
        re.I,
    ),
    # knex / Rails: dropTable("t"), remove_column :t, :c, drop_table :t
    re.compile(rf"\.(?:dropTable(?:IfExists)?|renameTable)\s*\(\s*{_Q}(\w{{1,64}}){_Q}()"),
    re.compile(
        r"\b(?:remove_column|rename_column|change_column|add_column|drop_table|rename_table)"
        r"\s*\(?\s*:(\w{1,64})(?:\s*,\s*:(\w{1,64}))?"
    ),
)

# which created objects excuse which rule: "table" = only a table created in
# the PR (a NOT NULL column added to an existing table still fails on its rows)
_EXCUSE_KIND = {
    "ido.money.migration-drop-column": "column",
    "ido.money.migration-drop-table": "table",
    "ido.money.migration-rename": "column",
    "ido.money.migration-type-narrowing": "column",
    "ido.money.migration-type-change": "column",
    "ido.money.migration-not-null-no-default": "table",
    "ido.money.migration-set-not-null": "table",
}


def _first(m: re.Match[str], start: int, count: int) -> str | None:
    for g in m.groups()[start : start + count]:
        if g:
            return g.lower()
    return None


@dataclass
class CreatedObjects:
    tables: set[str] = field(default_factory=set)
    columns: set[tuple[str, str]] = field(default_factory=set)

    def add_from(
        self, path: str, text: str, changed: set[int], *, deadline: float | None = None
    ) -> None:
        """Record what the added lines of one migration file create.

        Past `deadline` it stops early: fewer created objects only means
        more hits are kept, never fewer."""
        if _DOWN_FILE.search(path):
            return
        lines = text.splitlines()
        for n in sorted(changed):
            if deadline is not None and time.monotonic() > deadline:
                return
            idx = n - 1
            if idx < 0 or idx >= len(lines) or is_comment(lines[idx]):
                continue
            line = lines[idx]
            if not re.search(r"create|add", line, re.I):
                continue
            scope = enclosing_scope(lines, idx)
            if scope == UNKNOWN_SCOPE or _ROLLBACK_SCOPE.search(scope):
                continue
            body = statement(lines, idx)[0]
            for m in _CREATE_TABLE.finditer(body):
                name = next((g for g in m.groups() if g), None)
                if name:
                    self.tables.add(name.lower())
            for m in _ADD_COLUMN.finditer(body):
                groups = [g for g in m.groups() if g]
                if len(groups) >= 2:
                    self.columns.add((groups[0].lower(), groups[1].lower()))

    def excused(self, hit: Hit, lines: list[str]) -> bool:
        """True when the hit drops/changes an object this PR created."""
        kind = _EXCUSE_KIND.get(hit.rule.id)
        if kind is None or not (self.tables or self.columns):
            return False
        idx = hit.line - 1
        if idx < 0 or idx >= len(lines):
            return False
        target = target_of(statement(lines, idx)[0])
        if target is None:
            return False
        table, column = target
        if table in self.tables:
            return True
        return kind == "column" and column is not None and (table, column) in self.columns


def target_of(stmt: str) -> tuple[str, str | None] | None:
    """(table, column) a migration statement works on, lower-cased; None if unknown."""
    for rx in _TARGETS:
        m = rx.search(stmt)
        if m is None:
            continue
        table = _first(m, 0, 1)
        if table is None:
            continue
        return table, _first(m, 1, len(m.groups()) - 1)
    return None
