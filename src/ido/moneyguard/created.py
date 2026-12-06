"""Tables and columns a migration creates and then drops (review of PR #41).

Dropping, renaming, retyping or tightening a table or column that the same
migration has just created loses no data: it never held production rows. Such
a hit is DEMOTED (MEDIUM, through the verifier), never suppressed: Ted's
rule from review round 3, because a hidden data-loss bug costs far more than
a noisy one.

A hit is only a demotion candidate when all of these hold (round 3 closed
each way the round 2 exception hid a real drop):

- the object is created on an added line of the SAME file, in the SAME
  function (`upgrade`, `change`, module level for SQL and Django operation
  lists), on a line BEFORE the hit; a re-add after the drop does not count;
- the creation is code: string literals and comments are stripped first, so
  `"op.create_table('payments')"` or `-- CREATE TABLE payments` is nothing;
- `CREATE TABLE IF NOT EXISTS`, `createTableIfNotExists`, `if_not_exists=True`
  and `ADD COLUMN IF NOT EXISTS` never count: the object may already exist
  with production rows;
- the schema matches exactly (`staging.payments` is not `public.payments`,
  and an unqualified name is not a qualified one);
- the statement works on exactly one object (`DROP TABLE tmp, payments` is
  never demoted);
- no creation inside a rollback function or a `*.down.sql` file counts.

The guard then checks the rest of the repository (`guard.repo_mentions`): if
any other migration file names the table (and, for a column, the column too),
the object may have existed before this PR and the hit stays HIGH.

Every regex is linear (bounded gaps) and reads one statement at a time
(`rules.MAX_STATEMENT_CHARS` at most).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import codeview
from .rules import UNKNOWN_SCOPE, Hit, enclosing_scope, is_comment, statement

_ROLLBACK_SCOPE = re.compile(r"^(downgrade|down|backwards|rollback|revert|reverse\w*)$", re.I)
_DOWN_FILE = re.compile(r"(^|[/._-])down\.sql$", re.I)

_Q = r"[\"'`]"
_ID = r"\w{1,64}"
# optionally schema-qualified SQL name, quoted or not: schema.table / "s"."t" / `t`
_NAME = rf"[\"'`]?(?:(?P<schema>{_ID})[\"'`]?\.[\"'`]?)?(?P<table>{_ID})[\"'`]?"
_SCHEMA_KW = re.compile(rf"\bschema\s*=\s*{_Q}({_ID}){_Q}")
_IF_NOT_EXISTS = re.compile(r"\bif_not_exists\s*(?:=\s*True|:\s*true)\b|IfNotExists", re.I)
# ALTER TABLE ... ADD <constraint>, not a column
_ADD_NOT_COLUMN = r"(?!(?:COLUMN|CONSTRAINT|PRIMARY|FOREIGN|UNIQUE|INDEX|KEY|CHECK|IF)\b)"

# statements that create a table (named groups: schema?, table)
_CREATE_TABLE: tuple[re.Pattern[str], ...] = (
    re.compile(rf"\bop\.create_table\s*\(\s*{_Q}(?P<table>{_ID}){_Q}"),
    re.compile(rf"\bmigrations\.CreateModel\s*\(\s*(?:name\s*=\s*)?{_Q}(?P<table>{_ID}){_Q}"),
    re.compile(
        rf"\bCREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE\s+(?!IF\s+NOT\s+EXISTS\b){_NAME}",
        re.I,
    ),
    re.compile(rf"\.createTable\s*\(\s*{_Q}(?P<table>{_ID}){_Q}"),
    re.compile(rf"(?<![.\w])create_table\s*\(?\s*[:\"'](?P<table>{_ID})"),
)
# statements that add a column (schema?, table, column)
_ADD_COLUMN: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\bop\.add_column\s*\(\s*{_Q}(?P<table>{_ID}){_Q}\s*,\s*(?:sa\.)?Column\s*\(\s*"
        rf"{_Q}(?P<column>{_ID}){_Q}"
    ),
    re.compile(
        rf"\bmigrations\.AddField\s*\(\s*model_name\s*=\s*{_Q}(?P<table>{_ID}){_Q}\s*,\s*"
        rf"name\s*=\s*{_Q}(?P<column>{_ID}){_Q}"
    ),
    re.compile(
        rf"\bALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?{_NAME}\s+ADD\s+(?:COLUMN\s+)?"
        rf"{_ADD_NOT_COLUMN}[\"'`]?(?P<column>{_ID})",
        re.I,
    ),
    re.compile(rf"(?<![.\w])add_column\s*\(?\s*:(?P<table>{_ID})\s*,\s*:(?P<column>{_ID})"),
)

# the object a migration hit touches (schema?, table, column?)
_TARGETS: tuple[re.Pattern[str], ...] = (
    # Alembic: op.drop_column("t", "c"), op.alter_column("t", "c"), op.drop_table("t"), ...
    re.compile(
        rf"\bop\.\w{{1,40}}\s*\(\s*{_Q}(?P<table>{_ID}){_Q}(?:\s*,\s*{_Q}(?P<column>{_ID}){_Q})?"
    ),
    # Django: RemoveField(model_name="m", name="f"), RenameField(model_name, old_name=)
    re.compile(
        rf"\bmodel_name\s*=\s*{_Q}(?P<table>{_ID}){_Q}\s*,\s*(?:old_)?name\s*=\s*"
        rf"{_Q}(?P<column>{_ID}){_Q}"
    ),
    re.compile(
        rf"\bmigrations\.(?:DeleteModel|RenameModel)\s*\(\s*(?:\w{{1,20}}\s*=\s*)?"
        rf"{_Q}(?P<table>{_ID}){_Q}"
    ),
    # SQL: ALTER TABLE t DROP|ALTER|RENAME COLUMN c / ALTER TABLE t ADD ... / RENAME TO
    re.compile(
        rf"\bALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?{_NAME}\s+"
        rf"(?:(?:DROP|ALTER|RENAME|MODIFY|CHANGE)\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?"
        rf"[\"'`]?(?P<column>{_ID})|ADD\b|RENAME\s+TO\b)",
        re.I,
    ),
    re.compile(
        rf"\b(?:DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?|TRUNCATE\s+(?:TABLE\s+)?|DELETE\s+FROM\s+)"
        rf"{_NAME}(?P<more>\s*,)?",
        re.I,
    ),
    # knex / Rails: dropTable("t"), remove_column :t, :c, drop_table :t
    re.compile(rf"\.(?:dropTable(?:IfExists)?|renameTable)\s*\(\s*{_Q}(?P<table>{_ID}){_Q}"),
    re.compile(
        r"\b(?:remove_column|rename_column|change_column|add_column|drop_table|rename_table)"
        rf"\s*\(?\s*:(?P<table>{_ID})(?:\s*,\s*:(?P<column>{_ID}))?"
    ),
)
_SQL_KEYWORDS = {"column", "constraint", "if", "only", "exists", "add", "to"}

# which created objects can demote which rule: "table" = only a table created
# in the migration (a NOT NULL column added to an existing table still fails)
_EXCUSE_KIND = {
    "ido.money.migration-drop-column": "column",
    "ido.money.migration-drop-table": "table",
    "ido.money.migration-rename": "column",
    "ido.money.migration-type-narrowing": "column",
    "ido.money.migration-type-change": "column",
    "ido.money.migration-not-null-no-default": "table",
    "ido.money.migration-set-not-null": "table",
}


@dataclass(frozen=True)
class DbObject:
    schema: str | None
    table: str
    column: str | None = None  # None: the table itself


@dataclass(frozen=True)
class Creation:
    path: str
    scope: str
    line: int  # 1-based
    obj: DbObject


def _lower(v: str | None) -> str | None:
    return v.lower() if v else None


def _obj(m: re.Match[str], stmt: str, *, column: bool) -> DbObject | None:
    groups = m.groupdict()
    table = _lower(groups.get("table"))
    if table is None:
        return None
    schema = _lower(groups.get("schema"))
    if schema is None and stmt.lstrip().startswith("op."):
        kw = _SCHEMA_KW.search(stmt)
        schema = _lower(kw.group(1)) if kw else None
    col = _lower(groups.get("column")) if column else None
    return DbObject(schema=schema, table=table, column=col)


def creations_in(stmt: str, code: str) -> list[tuple[DbObject, int]]:
    """Objects one statement creates, with the offset of each creating call.

    `code` is `stmt` with strings and comments blanked (codeview.strip): a
    creating call must start in code. IF NOT EXISTS forms never count."""
    if _IF_NOT_EXISTS.search(code):
        return []
    found: list[tuple[DbObject, int]] = []
    for rx, is_column in [(p, False) for p in _CREATE_TABLE] + [(p, True) for p in _ADD_COLUMN]:
        for m in rx.finditer(stmt):
            if not codeview.in_code(code, stmt, m.start()):
                continue
            obj = _obj(m, stmt, column=is_column)
            if obj is not None and not (is_column and obj.column is None):
                found.append((obj, m.start()))
    return found


@dataclass
class CreatedObjects:
    creations: list[Creation] = field(default_factory=list)

    def add_from(
        self, path: str, text: str, changed: set[int], *, deadline: float | None = None
    ) -> None:
        """Record what the added lines of one migration file create.

        Past `deadline` it stops early: fewer creations only means fewer
        demotions, never a hidden finding."""
        if _DOWN_FILE.search(path):
            return
        lines = text.splitlines()
        code_lines = codeview.strip("\n".join(lines), path).split("\n")
        if len(code_lines) != len(lines):
            return
        for n in sorted(changed):
            if deadline is not None and time.monotonic() > deadline:
                return
            idx = n - 1
            if idx < 0 or idx >= len(lines) or is_comment(lines[idx]):
                continue
            if not re.search(r"create|add", code_lines[idx], re.I):
                continue
            scope = enclosing_scope(lines, idx)
            if scope == UNKNOWN_SCOPE or _ROLLBACK_SCOPE.search(scope):
                continue
            body, end = statement(lines, idx)
            code = "\n".join(code_lines[idx : end + 1])[: len(body)]
            for obj, _ in creations_in(body, code):
                self.creations.append(Creation(path=path, scope=scope, line=n, obj=obj))

    def candidate(self, hit: Hit, path: str, lines: list[str]) -> DbObject | None:
        """The object this hit drops or changes when the same function of the
        same file created it on an earlier added line; None otherwise."""
        kind = _EXCUSE_KIND.get(hit.rule.id)
        if kind is None or not self.creations:
            return None
        idx = hit.line - 1
        if idx < 0 or idx >= len(lines):
            return None
        target = target_of(statement(lines, idx)[0])
        if target is None:
            return None
        scope = enclosing_scope(lines, idx)
        if scope == UNKNOWN_SCOPE:
            return None
        for c in self.creations:
            if c.path != path or c.scope != scope or c.line >= hit.line:
                continue
            if c.obj.schema != target.schema or c.obj.table != target.table:
                continue
            if c.obj.column is None:  # the table itself was created
                return target
            if kind == "column" and target.column is not None and c.obj.column == target.column:
                return target
        return None


def target_of(stmt: str) -> DbObject | None:
    """The single object a migration statement works on, lower-cased.

    None when unknown, or when the statement names more than one object
    (`DROP TABLE a, b`, two statements on one line): a demotion must never
    carry a second, real drop with it."""
    found: set[DbObject] = set()
    for rx in _TARGETS:
        for m in rx.finditer(stmt):
            if m.groupdict().get("more"):
                return None
            obj = _obj(m, stmt, column=True)
            if obj is None or obj.table in _SQL_KEYWORDS:
                continue
            found.add(obj)
    if len(found) != 1:
        return None
    return next(iter(found))


def mentions(text: str, obj: DbObject) -> bool:
    """True when a migration file names the object (its table, and for a
    column the column too): it may have created it, so it existed before."""
    if not re.search(rf"\b{re.escape(obj.table)}\b", text, re.I):
        return False
    return obj.column is None or bool(re.search(rf"\b{re.escape(obj.column)}\b", text, re.I))
