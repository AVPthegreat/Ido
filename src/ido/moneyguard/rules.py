r"""Line-rule engine for the money and data-loss guard (APPROVAL.md P0-3).

Rules are data (`static_analysis/rules/money/moneyguard.yml`); this module
loads and validates them once and runs them over one file at a time. It is
pure Python on purpose: no Semgrep binary, no network, deterministic, and fast
enough to run on every PR (one regex pass per changed line).

Every rule regex is written to run in linear time (bounded gaps, possessive
or atomic groups: no `[^\n]*\w*(kw)\w*[^\n]*` shapes that backtrack
quadratically on a long line), and the engine only ever hands a regex short
text: a changed line over `MAX_LINE_CHARS` is scanned in overlapping
windows of that length in a migration (review round 4: a one-line SQL
migration must not hide a DROP) and reported back as not checked anywhere
else (minified code would only give false alarms), context lines are cut to that length and a
statement to `MAX_STATEMENT_CHARS`. A `deadline` stops a scan cleanly
(`ScanTimeout` carries the hits found so far).

Only lines the PR added or changed are matched (the guard reports what this
PR introduces), but the window and file-level conditions read the whole head
file, so a signature check elsewhere in the handler file still counts.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ido.db.models import FindingCategory, FindingSeverity

from . import codeview
from .reverse import NONE as NO_REVERSE
from .reverse import ReverseScopes, reverse_scopes

RULES_FILE = (
    Path(__file__).resolve().parent.parent
    / "static_analysis"
    / "rules"
    / "money"
    / "moneyguard.yml"
)

_SEV_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
# a statement may continue over this many extra lines (open brackets)
MAX_STATEMENT_LINES = 12
# a changed line longer than this is scanned in windows of this length that
# overlap by LONG_LINE_OVERLAP (so a match up to that long is never cut in
# two); longer context lines are cut to it
MAX_LINE_CHARS = 2048
LONG_LINE_OVERLAP = 256
MAX_STATEMENT_CHARS = 4 * MAX_LINE_CHARS
# whole-file conditions (file_requires / file_unless) read at most this much
# code; the guard already skips bigger files (`static_max_file_bytes`)
MAX_FILE_CHARS = 512_000
# migration content markers are searched in this much of the file (all of
# any file the guard scans)
MAX_MARKER_CHARS = MAX_FILE_CHARS
# a function-scope window looks back at most this many lines
MAX_SCOPE_LINES = 400
# a window's text (lines, plus followed assignments) is cut to this length;
# the lines nearest the hit are kept
MAX_WINDOW_CHARS = 64_000
_BARE_ARG_RE = re.compile(r"(?:[(,=]|\*\*|\.\.\.)\s*([A-Za-z_]\w{0,63})\s*(?=[,)}])")
_COMMENT_PREFIXES = ("#", "//", "--", "/*", "* ", "*/")
_SCOPE_RE = re.compile(
    r"^\s*(?:"
    r"(?:async\s+)?def\s+(?P<py>\w+)"
    r"|(?:export\s+)?(?:async\s+)?function\s*\*?\s*(?P<fn>\w+)"
    r"|exports\.(?P<exp>\w+)\s*="
    r"|(?:const|let|var)\s+(?P<arrow>\w+)\s*=\s*(?:async\s*)?(?:\([^)\n]{0,200}\)|\w+)\s*=>"
    r"|(?P<prop>\w+)\s*:\s*(?:async\s+)?(?:function\b|\([^)\n]{0,200}\)\s*=>)"
    r"|(?:public\s+|private\s+|protected\s+)?(?:static\s+)?(?:async\s+)?"
    r"(?P<method>\w+)\s*\([^)\n]{0,200}\)\s*(?::\s*[\w<>\[\], ]{1,200})?\s*\{"
    r")"
)
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "with", "function"}


class RuleError(ValueError):
    """The rule file is malformed (caught by the unit tests, never at runtime)."""


class ScanTimeout(Exception):
    """The scan reached its deadline; `hits` are the ones found before it."""

    def __init__(self, hits: list[Hit]) -> None:
        super().__init__("money guard scan deadline reached")
        self.hits = hits


@dataclass(frozen=True)
class Window:
    pattern: re.Pattern[str]
    before: int
    after: int
    # `scope: function`: the window also reaches back to the start of the
    # top-level block (function, class) the line sits in, and covers the
    # assignment of any variable passed bare to the call (`opts`, `headers`)
    function_scope: bool = False
    # `scope: call`: only the matched statement plus the assignments of the
    # variables passed bare to it (no surrounding lines)
    call_scope: bool = False
    # `strip_strings: true`: string contents and comments are blanked before
    # the pattern is searched (a log line naming a key is not a key); a
    # literal that is one key-like token ("Idempotency-Key") is kept
    strip_strings: bool = False


@dataclass(frozen=True)
class Demote:
    """`demote_unless` entry: when it holds, the hit is kept but demoted to
    MEDIUM severity and confidence, so it goes through the verifier instead
    of posting on its own (Ted's rule, review round 3 of PR #41: an
    exception may demote a finding, never suppress it)."""

    window: Window
    reason: str
    # the matched statement must match this (e.g. a Razorpay order call)
    call_requires: re.Pattern[str] | None = None
    # every regex must appear in the file's code (comments and strings out)
    file_requires: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class MoneyRule:
    id: str
    family: str
    title: str
    message: str
    fix: str
    severity: FindingSeverity
    category: FindingCategory
    confidence: str
    cwe: tuple[str, ...]
    match: re.Pattern[str]
    paths: re.Pattern[str] | None
    exclude_paths: re.Pattern[str] | None
    not_match: re.Pattern[str] | None = None
    file_requires: tuple[re.Pattern[str], ...] = ()
    file_unless: tuple[re.Pattern[str], ...] = ()
    near_requires: Window | None = None
    near_unless: Window | None = None
    # `skip_scopes: migration_reverse`: skipped inside the framework's exact
    # reverse step only (Alembic downgrade, Knex/Rails down, Django
    # reverse_code), resolved per file by `reverse.reverse_scopes`
    skip_reverse: bool = False
    once_per_file: bool = False
    demote_unless: tuple[Demote, ...] = ()
    # `paths: migration`: also applies to a file that is a migration by its
    # content (`RuleSet.is_migration`), whatever its path
    migration_only: bool = False

    def applies_to(self, path: str, *, is_migration: bool = False) -> bool:
        """The rule runs on `path`. `is_migration`: the file is a migration
        by its content (see `RuleSet.is_migration`)."""
        if self.exclude_paths is not None and self.exclude_paths.search(path):
            return False
        if self.migration_only and is_migration:
            return True
        return self.paths is None or bool(self.paths.search(path))


@dataclass(frozen=True)
class RuleSet:
    version: str
    rules: tuple[MoneyRule, ...]
    migration_paths: re.Pattern[str]
    # `defaults.migration_markers`: a file whose text matches every regex of
    # one group is a migration whatever its path (review round 5)
    migration_markers: tuple[tuple[re.Pattern[str], ...], ...] = ()

    def is_migration(self, path: str, text: str = "") -> bool:
        """`path` is a migration: by its path (`migration_paths`, `.prisma`)
        or by a content marker in the first `MAX_MARKER_CHARS` of `text`."""
        if self.migration_paths.search(path) or path.endswith(".prisma"):
            return True
        head = text[:MAX_MARKER_CHARS]
        return any(all(p.search(head) for p in group) for group in self.migration_markers)

    def by_id(self, rule_id: str) -> MoneyRule:
        for r in self.rules:
            if r.id == rule_id:
                return r
        raise KeyError(rule_id)


@dataclass
class Hit:
    rule: MoneyRule
    line: int  # 1-based, new side
    end_line: int
    snippet: str  # the stripped first line (never secrets: money rules only)
    extra: dict[str, Any] = field(default_factory=dict)


def _compile(raw: str, *, flags: int, where: str) -> re.Pattern[str]:
    try:
        return re.compile(raw, flags)
    except re.error as exc:
        raise RuleError(f"{where}: bad regex: {exc}") from exc


def _window(raw: Any, *, flags: int, where: str) -> Window | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or "pattern" not in raw:
        raise RuleError(f"{where}: needs a mapping with 'pattern'")
    scope = raw.get("scope")
    if scope not in (None, "function", "call"):
        raise RuleError(f"{where}: scope must be 'function' or 'call'")
    return Window(
        pattern=_compile(str(raw["pattern"]), flags=flags, where=where),
        before=int(raw.get("before", 0)),
        after=int(raw.get("after", 0)),
        function_scope=scope == "function",
        call_scope=scope == "call",
        strip_strings=bool(raw.get("strip_strings", False)),
    )


def _demotes(raw: Any, *, flags: int, where: str) -> tuple[Demote, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise RuleError(f"{where}: demote_unless must be a list")
    out: list[Demote] = []
    for item in raw:
        window = _window(item, flags=flags, where=where)
        if window is None or not item.get("reason"):
            raise RuleError(f"{where}: demote_unless entries need 'pattern' and 'reason'")
        out.append(
            Demote(
                window=window,
                reason=" ".join(str(item["reason"]).split()),
                call_requires=(
                    _compile(str(item["call_requires"]), flags=flags, where=where)
                    if item.get("call_requires")
                    else None
                ),
                file_requires=_patterns(item.get("file_requires"), flags=flags, where=where),
            )
        )
    return tuple(out)


def _patterns(raw: Any, *, flags: int, where: str) -> tuple[re.Pattern[str], ...]:
    if raw is None:
        return ()
    items = raw if isinstance(raw, list) else [raw]
    return tuple(_compile(str(p), flags=flags, where=where) for p in items)


SKIP_REVERSE = "migration_reverse"


def _skip_reverse(raw: Any, *, where: str) -> bool:
    """`skip_scopes` takes one value, `migration_reverse`. A name pattern
    (`reverse\\w*`) is refused: a forward function named `reverse_legacy`
    hid a DROP TABLE (review round 4)."""
    if raw is None:
        return False
    if raw != SKIP_REVERSE:
        raise RuleError(f"{where}: skip_scopes must be {SKIP_REVERSE!r} (no name patterns)")
    return True


def parse_rules(data: dict[str, Any]) -> RuleSet:
    """Validate and compile a rule document (the YAML, already parsed)."""
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise RuleError("rule file needs a top-level 'rules' list")
    defaults = data.get("defaults") or {}
    code = _compile(str(defaults.get("code_paths", r".")), flags=re.I, where="defaults")
    migration = _compile(
        str(defaults.get("migration_paths", r"migrations?/")), flags=re.I, where="defaults"
    )
    markers = _markers(defaults.get("migration_markers"))
    tests = _compile(str(defaults.get("test_paths", r"(^|/)tests?/")), flags=re.I, where="defaults")
    # docs never run (a README that warns about --accept-data-loss is not a deploy script)
    docs_raw = defaults.get("doc_paths")
    if docs_raw:
        tests = _compile(f"(?:{tests.pattern})|(?:{docs_raw})", flags=re.I, where="defaults")
    seen: set[str] = set()
    rules: list[MoneyRule] = []
    for item in data["rules"]:
        rid = str(item.get("id", ""))
        if not rid.startswith("ido.money.") or rid in seen:
            raise RuleError(f"rule id {rid!r} must be unique and start with 'ido.money.'")
        seen.add(rid)
        for key in ("title", "message", "fix", "match", "severity", "category"):
            if not item.get(key):
                raise RuleError(f"{rid}: missing {key}")
        flags = re.M if item.get("case_sensitive") else re.I | re.M
        sev = str(item["severity"])
        if sev not in _SEV_RANK:
            raise RuleError(f"{rid}: unknown severity {sev}")
        paths_raw = item.get("paths")
        paths: re.Pattern[str] | None
        migration_only = paths_raw == "migration"
        if paths_raw in (None, "code"):
            paths = code
        elif paths_raw == "migration":
            paths = migration
        elif paths_raw == "any":
            paths = None
        else:
            paths = _compile(str(paths_raw), flags=re.I, where=rid)
        exclude = tests
        if item.get("exclude_paths"):
            exclude = _compile(
                f"(?:{tests.pattern})|(?:{item['exclude_paths']})", flags=re.I, where=rid
            )
        rules.append(
            MoneyRule(
                id=rid,
                family=str(item.get("family") or rid),
                title=str(item["title"]).strip(),
                message=" ".join(str(item["message"]).split()),
                fix=" ".join(str(item["fix"]).split()),
                severity=FindingSeverity(sev),
                category=FindingCategory(str(item["category"])),
                confidence=str(item.get("confidence", "MEDIUM")).upper(),
                cwe=tuple(str(c) for c in item.get("cwe", [])),
                match=_compile(str(item["match"]), flags=flags, where=rid),
                paths=paths,
                exclude_paths=exclude,
                not_match=(
                    _compile(str(item["not_match"]), flags=flags, where=rid)
                    if item.get("not_match")
                    else None
                ),
                file_requires=_patterns(item.get("file_requires"), flags=flags, where=rid),
                file_unless=_patterns(item.get("file_unless"), flags=flags, where=rid),
                near_requires=_window(item.get("near_requires"), flags=flags, where=rid),
                near_unless=_window(item.get("near_unless"), flags=flags, where=rid),
                skip_reverse=_skip_reverse(item.get("skip_scopes"), where=rid),
                once_per_file=bool(item.get("once_per_file", False)),
                demote_unless=_demotes(item.get("demote_unless"), flags=flags, where=rid),
                migration_only=migration_only,
            )
        )
    return RuleSet(
        version=str(data.get("version", "moneyguard-rules")),
        rules=tuple(rules),
        migration_paths=migration,
        migration_markers=markers,
    )


def _markers(raw: Any) -> tuple[tuple[re.Pattern[str], ...], ...]:
    """`migration_markers`: a list whose items are one regex or a list of
    regexes that must all match (case-sensitive, multi-line)."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise RuleError("defaults: migration_markers must be a list")
    groups: list[tuple[re.Pattern[str], ...]] = []
    for item in raw:
        parts = item if isinstance(item, list) else [item]
        if not parts or not all(isinstance(x, str) and x for x in parts):
            raise RuleError("defaults: each migration marker is a regex or a list of regexes")
        groups.append(tuple(_compile(x, flags=re.M, where="migration_markers") for x in parts))
    return tuple(groups)


@lru_cache(maxsize=4)
def load_rules(path: str | None = None) -> RuleSet:
    source = Path(path) if path else RULES_FILE
    return parse_rules(yaml.safe_load(source.read_text(encoding="utf-8")))


# -- per-file helpers ---------------------------------------------------------


def is_comment(line: str) -> bool:
    return line.lstrip().startswith(_COMMENT_PREFIXES)


def _depth_change(line: str) -> int:
    """Bracket balance of one line, ignoring brackets inside simple strings."""
    depth = 0
    quote = ""
    prev = ""
    for ch in line:
        if quote:
            if ch == quote and prev != "\\":
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch == "#" and not line.lstrip().startswith(("#!", "#[")):
            # a Python/Ruby trailing comment; harmless for JS (# is rare there)
            break
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        prev = ch
    return depth


def statement(lines: list[str], idx: int, depths: dict[int, int] | None = None) -> tuple[str, int]:
    """The statement starting at lines[idx] and its last index (0-based).

    `depths` memoises each line's bracket balance across calls (one scan)."""
    memo: dict[int, int] = {} if depths is None else depths

    def depth_of(j: int) -> int:
        if j not in memo:
            memo[j] = _depth_change(lines[j])
        return memo[j]

    depth = depth_of(idx)
    end = idx
    while depth > 0 and end + 1 < len(lines) and end - idx < MAX_STATEMENT_LINES:
        end += 1
        depth += depth_of(end)
    return "\n".join(lines[idx : end + 1])[:MAX_STATEMENT_CHARS], end


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


UNKNOWN_SCOPE = "?"


def _scope_at(lines: list[str], idx: int) -> tuple[int, str] | None:
    """(index, name) of the function the line sits in; (-1, '') at module
    level; None when not found within `MAX_SCOPE_LINES` (so a file of
    thousands of indented hits stays linear)."""
    cur = _indent(lines[idx])
    stop = idx - MAX_SCOPE_LINES
    for j in range(idx - 1, -1, -1):
        if j < stop:
            return None
        text = lines[j]
        if not text.strip() or _indent(text) >= cur:
            continue
        m = _SCOPE_RE.match(text)
        if m:
            name = next((v for v in m.groupdict().values() if v), "")
            if name and name not in _JS_KEYWORDS:
                return j, name
        if _indent(text) == 0:
            return -1, ""
    return -1, ""


def enclosing_scope(lines: list[str], idx: int) -> str:
    """Name of the function the line sits in ('' at module level,
    `UNKNOWN_SCOPE` past `MAX_SCOPE_LINES`)."""
    found = _scope_at(lines, idx)
    return UNKNOWN_SCOPE if found is None else found[1]


def top_level_start(lines: list[str], idx: int) -> int:
    """Index of the top-level line (indent 0) the line at `idx` belongs to:
    the header of the outermost enclosing block, or `idx` itself at module
    level (looks back `MAX_SCOPE_LINES` at most)."""
    if _indent(lines[idx]) == 0:
        return idx
    stop = max(0, idx - MAX_SCOPE_LINES)
    for j in range(idx - 1, stop - 1, -1):
        text = lines[j]
        if text.strip() and not is_comment(text) and _indent(text) == 0:
            return j
    return stop


def _assignments(
    lines: list[str], names: list[str], lo: int, hi: int, src: list[str] | None = None
) -> list[str]:
    """Statements assigning any of `names` (`opts = {...}`, `const headers = ...`)
    in lines[lo:hi] or at module level (indent 0) before `hi`, within the
    last `5 * MAX_SCOPE_LINES` lines. The text comes from `src` (the
    code-only view) when given."""
    if not names:
        return []
    assign = re.compile(
        r"^\s*(?:(?:const|let|var|final|val)\s+)?(?:self\.|this\.)?(?:"
        + "|".join(re.escape(n) for n in names)
        + r")\s*(?::\s*[\w\[\], .|]{1,80})?=(?!=)"
    )
    out: list[str] = []
    for j in range(max(0, hi - 5 * MAX_SCOPE_LINES), hi):
        text = lines[j]
        if j < lo and _indent(text) != 0:
            continue
        if assign.match(text) and not is_comment(text):
            stmt, last = statement(lines, j)
            out.append(stmt if src is None else "\n".join(src[j : last + 1])[:MAX_STATEMENT_CHARS])
            if len(out) >= 20:
                break
    return out


def _window_text(
    lines: list[str], idx: int, end: int, w: Window, text_lines: list[str] | None = None
) -> str:
    """The text a window pattern is searched in. `text_lines` (same length
    as `lines`): the code-only view used when the window strips strings;
    the structure (scopes, statements, assignments) is read from `lines`."""
    src = text_lines if (w.strip_strings and text_lines is not None) else lines
    lo = max(0, idx - w.before)
    hi = min(len(lines), end + w.after + 1)
    if not (w.function_scope or w.call_scope):
        return "\n".join(src[j] for j in range(lo, hi) if not is_comment(lines[j]))[
            -MAX_WINDOW_CHARS:
        ]
    # function scope: from the enclosing function's header (not the code
    # above it, which belongs to another function), plus the assignments of
    # variables passed bare to the call, in this top-level block or module level.
    # call scope: the statement itself plus those assignments.
    body = statement(lines, idx)[0]
    names = list(dict.fromkeys(_BARE_ARG_RE.findall(body)))[:20]
    assigned = _assignments(lines, names, top_level_start(lines, idx), hi, src)
    if w.call_scope:
        own = "\n".join(src[idx : end + 1])[:MAX_STATEMENT_CHARS]
        return "\n".join([own, *assigned])[: 2 * MAX_WINDOW_CHARS]
    found = _scope_at(lines, idx)
    if found is not None and found[0] >= 0:
        lo = found[0]
    text = "\n".join(src[j] for j in range(lo, hi) if not is_comment(lines[j]))[-MAX_WINDOW_CHARS:]
    return "\n".join([text, *assigned])[: 2 * MAX_WINDOW_CHARS]


def scan_text(
    path: str,
    text: str,
    changed: set[int] | None,
    ruleset: RuleSet,
    *,
    deadline: float | None = None,
    max_file_chars: int = MAX_FILE_CHARS,
    long_lines: list[int] | None = None,
    is_migration: bool | None = None,
) -> list[Hit]:
    """All rule hits on the changed lines of one file (`changed=None`: every line).

    A changed line over `MAX_LINE_CHARS` is scanned in windows when the file
    is a migration; elsewhere its number is appended to `long_lines` (the
    guard counts the file as not fully checked, so the risk is never "none"
    or "low" for it).

    `deadline` (a `time.monotonic()` value): past it, `ScanTimeout` is raised
    with the hits found so far. It is checked before and between the
    whole-file conditions too, which read at most `max_file_chars` of code.

    `is_migration` (default: `ruleset.is_migration(path, text)`): the file
    is a migration, by path or by a content marker.
    """
    path_is_migration = ruleset.is_migration(path, text) if is_migration is None else is_migration
    rules = [r for r in ruleset.rules if r.applies_to(path, is_migration=path_is_migration)]
    if not rules:
        return []
    # long lines are cut for context; a long *changed* line is scanned in
    # windows below. The whole-file conditions read the full lines (bounded
    # by max_file_chars), so money context past the cut still counts.
    raw_lines = text.splitlines()
    lines = [ln[:MAX_LINE_CHARS] for ln in raw_lines]
    code_only = "\n".join(ln for ln in raw_lines if not is_comment(ln))[: max(0, max_file_chars)]
    active = _active_rules(rules, code_only, deadline)
    hits: list[Hit] = []
    reported: set[str] = set()
    depths: dict[int, int] = {}
    # code-only view (strings and comments blanked), built once when a
    # window or a demote condition needs it
    stripped: list[list[str]] = []
    stripped_file: list[str] = []
    file_found: dict[tuple[str, int], bool] = {}
    reverse: list[ReverseScopes] = []

    def code_lines() -> list[str]:
        if not stripped:
            view = codeview.strip("\n".join(lines), path, keep_keys=True).split("\n")
            stripped.append(view if len(view) == len(lines) else lines)
        return stripped[0]

    def in_file_code(p: re.Pattern[str]) -> bool:
        key = (p.pattern, p.flags)
        if key not in file_found:
            if not stripped_file:
                stripped_file.append(
                    codeview.strip("\n".join(lines), path)[: max(0, max_file_chars)]
                )
            file_found[key] = p.search(stripped_file[0]) is not None
        return file_found[key]

    def in_reverse_step(idx: int) -> bool:
        if not reverse:
            if _past(deadline):
                raise ScanTimeout(_collapse_families(hits))
            reverse.append(reverse_scopes(path, text) if path_is_migration else NO_REVERSE)
        found = _scope_at(lines, idx)
        header = lines[found[0]] if found is not None and found[0] >= 0 else None
        return reverse[0].covers(idx + 1, header)

    def check(
        rule: MoneyRule,
        body: str,
        first_len: int,
        idx: int,
        win: Callable[[Window], str],
        window_of_long_line: bool = False,
    ) -> Hit | None:
        """The rule's hit on the statement `body` (its match must start in
        the first `first_len` characters), or None. For a window of a long
        line the snippet is the text around the match."""
        m = rule.match.search(body)
        if m is None or m.start() >= first_len:
            return None
        if rule.not_match is not None and rule.not_match.search(body):
            return None
        if rule.near_requires is not None and not rule.near_requires.pattern.search(
            win(rule.near_requires)
        ):
            return None
        if rule.near_unless is not None and rule.near_unless.pattern.search(win(rule.near_unless)):
            return None
        if rule.skip_reverse and in_reverse_step(idx):
            return None
        if window_of_long_line:
            snippet = body[max(0, m.start() - 40) : m.start() + 160]
        else:
            snippet = body.split("\n", 1)[0]
        hit = Hit(rule=rule, line=idx + 1, end_line=idx + 1, snippet=snippet.strip()[:200])
        for d in rule.demote_unless:
            if d.call_requires is not None and not d.call_requires.search(body):
                continue
            if not all(in_file_code(p) for p in d.file_requires):
                continue
            if d.window.pattern.search(win(d.window)):
                hit.extra["demoted"] = d.reason
                break
        return hit

    def add(hit: Hit) -> None:
        hits.append(hit)
        reported.add(hit.rule.id)

    for idx, line in enumerate(lines):
        n = idx + 1
        if changed is not None and n not in changed:
            continue
        if not line.strip() or is_comment(line):
            continue
        if _past(deadline):
            raise ScanTimeout(_collapse_families(hits))
        if len(raw_lines[idx]) > MAX_LINE_CHARS:
            if not path_is_migration:
                if long_lines is not None:
                    long_lines.append(n)
                continue
            for hit in _scan_long_line(
                raw_lines[idx], idx, path, active, reported, check, deadline
            ):
                add(hit)
            if _past(deadline):
                raise ScanTimeout(_collapse_families(hits))
            continue
        stmt: tuple[str, int] | None = None
        for rule in active:
            if rule.once_per_file and rule.id in reported:
                continue
            if _past(deadline):
                raise ScanTimeout(_collapse_families(hits))
            if stmt is None:
                stmt = statement(lines, idx, depths)
            body, end = stmt

            def win(w: Window, idx: int = idx, end: int = end) -> str:
                return _window_text(lines, idx, end, w, code_lines() if w.strip_strings else None)

            found = check(rule, body, len(line), idx, win)
            if found is not None:
                add(found)
    return _collapse_families(hits)


def _scan_long_line(
    raw: str,
    idx: int,
    path: str,
    active: list[MoneyRule],
    reported: set[str],
    check: Callable[[MoneyRule, str, int, int, Callable[[Window], str], bool], Hit | None],
    deadline: float | None,
) -> list[Hit]:
    """Hits on one changed line longer than `MAX_LINE_CHARS`.

    The line is read in windows of `MAX_LINE_CHARS` that overlap by
    `LONG_LINE_OVERLAP`; each window is the statement and the context of
    every condition (the code-only view of the window for `strip_strings`).
    A rule reports once per line (its first window that hits). Each window
    is short, so every regex stays linear; the deadline is checked per window.
    """
    out: list[Hit] = []
    done: set[str] = set()
    step = MAX_LINE_CHARS - LONG_LINE_OVERLAP
    for start in range(0, len(raw), step):
        if _past(deadline):
            break
        chunk = raw[start : start + MAX_LINE_CHARS]
        code: list[str] = []

        def win(w: Window, chunk: str = chunk, code: list[str] = code) -> str:
            if not w.strip_strings:
                return chunk
            if not code:
                code.append(codeview.strip(chunk, path, keep_keys=True))
            return code[0]

        for rule in active:
            if rule.id in done or (rule.once_per_file and rule.id in reported):
                continue
            hit = check(rule, chunk, len(chunk), idx, win, True)
            if hit is not None:
                done.add(rule.id)
                out.append(hit)
        if start + MAX_LINE_CHARS >= len(raw):
            break
    return out


def _past(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() > deadline


def _active_rules(
    rules: list[MoneyRule], code_only: str, deadline: float | None
) -> list[MoneyRule]:
    """Rules whose whole-file conditions hold; one regex at a time, with the
    deadline checked before each (every pattern is linear, see the module doc)."""
    cache: dict[tuple[str, int], bool] = {}

    def found(p: re.Pattern[str]) -> bool:
        key = (p.pattern, p.flags)
        if key not in cache:
            if _past(deadline):
                raise ScanTimeout([])
            cache[key] = p.search(code_only) is not None
        return cache[key]

    return [
        r
        for r in rules
        if all(found(p) for p in r.file_requires) and not any(found(p) for p in r.file_unless)
    ]


def _rank(h: Hit) -> int:
    """Severity rank of a hit; a demoted hit counts as medium at most."""
    rank = _SEV_RANK[h.rule.severity.value]
    return max(rank, _SEV_RANK["medium"]) if h.extra.get("demoted") else rank


def _collapse_families(hits: list[Hit]) -> list[Hit]:
    """One hit per (family, line): the most severe rule wins."""
    best: dict[tuple[str, int], Hit] = {}
    for h in hits:
        key = (h.rule.family, h.line)
        cur = best.get(key)
        if cur is None or _rank(h) < _rank(cur):
            best[key] = h
    return sorted(best.values(), key=lambda h: (h.line, h.rule.id))
