"""Money and data-loss guard: run the rules on a PR and grade its risk.

`run_moneyguard(files, fetch)` is what the static stage calls. It returns the
guard's findings as ordinary `StaticFinding`s (tool "moneyguard"), so they go
through the same diff placement, fusion, gate records, storage and inline
posting as Semgrep's, plus a per-PR `MoneyRisk` (none / low / high) for the
summary comment.

Trust: a finding of a HIGH-confidence rule (drop column, retry without an
idempotency key, ...) is authoritative like a Semgrep finding and skips the
verifier. Every other rule's finding is a *candidate*: the multi pipeline
sends it through G0, the G2 verifier and the judge like an agent finding;
the single pipeline (no verifier) stores it unposted and the reviewer sees it
as a hint. See `needs_verifier()`.

Risk levels (authoritative findings only; candidates count once posted):
  high        at least one high or critical authoritative finding on changed lines
  incomplete  not high, and at least one file was not checked (time budget,
              size limit, or a changed line over 2 KB outside a migration):
              never "none" or "low" when the guard did not look
  low         other findings or candidates, or the PR touches money or
              migration code and the rules found nothing (the model pass
              still looks at it)
  none        nothing money- or schema-related changed (money words in
              documentation files such as README.md do not count)

Exceptions demote, never suppress (Ted's rule, review round 3): a hit on a
table or column the same migration created just before, a retried Razorpay
order with a receipt, or a minor-unit conversion in a function that uses
Decimal is kept, at MEDIUM severity and confidence, so it goes through the
verifier instead of posting on its own.

Order: migration files first, then money files, then the rest, so a big early
file cannot use up the time budget before the migration is checked.

Cost bounds: files the chunker never reviews (lockfiles, vendored, generated,
minified) are skipped, EXCEPT migrations and money files a rule applies to:
those ignore `skip_reason` entirely (review round 4: a `-- DO NOT EDIT`
header or one added line over 1,000 characters hid a DROP TABLE). Changed
lines over `MAX_LINE_CHARS` are scanned in bounded windows. Head files over
`max_file_bytes` are not read and count as not checked; the whole run stops
at `time_budget_s`; either makes the level "incomplete" and the risk line
says so.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Literal

from ido.db.models import FindingSeverity
from ido.github.sanitize import code_span, one_line
from ido.review.chunking import skip_reason
from ido.review.diffmodel import FileDiff
from ido.static_analysis.analyzer import place_in_diff
from ido.static_analysis.models import StaticFinding, ToolRun

from .created import CreatedObjects, DbObject, mentions
from .rules import MAX_LINE_CHARS, Hit, RuleSet, ScanTimeout, load_rules, scan_text

TOOL = "moneyguard"
DEFAULT_TIME_BUDGET_S = 5.0
DEFAULT_MAX_FILE_BYTES = 512_000
# the repo check for a demotion reads at most this many other migrations of
# one directory; a bigger directory means "unknown", so no demotion
MAX_REPO_MIGRATIONS = 200
# ... and lists at most this many folders per PR (each listing is one API call
# of up to 2 s); past the cap the answer is "unknown", so the hit stays HIGH
MAX_REPO_FOLDERS = 20
# folder-per-migration layouts (Prisma `prisma/migrations/<ts>_x/migration.sql`,
# Diesel `migrations/<ts>_x/up.sql`): the file's own folder holds no other
# migration, so "no other migration names it" cannot be told from it
_FOLDER_PER_MIGRATION = re.compile(r"(^|/)(migration|up|down)\.sql$", re.I)
RiskLevel = Literal["none", "low", "incomplete", "high"]

# a changed line or path that makes the PR "money relevant" (risk low, and the
# focused model pass runs) even when no rule fires
_MONEY_WORDS = re.compile(
    r"razorpay|stripe|paypal|payment|refund|payout|invoice|billing|checkout|wallet|"
    r"\bcharge|\bbalance\b|\bcredits?\b|currency|\bprice\b|amount|paise|\bcents\b|subscription|ledger",
    re.I,
)
_HIGH = {FindingSeverity.critical, FindingSeverity.high}
# prose files: money words in documentation describe code, they are not code,
# so they never make a PR money relevant on their own (a migration by path or
# content marker still counts, and a rule that applies to the path still runs)
_DOCS_PATH = re.compile(r"\.(md|markdown|mdx|rst|adoc|asciidoc)$", re.I)


@dataclass
class MoneyRisk:
    level: RiskLevel = "none"
    high: int = 0
    other: int = 0
    reasons: list[str] = field(default_factory=list)  # rule titles, most severe first
    relevant_files: list[str] = field(default_factory=list)
    model_findings: int = 0  # posted money findings that went through the verifier
    candidates: int = 0  # findings of lower-confidence rules, sent to the verifier
    candidate_high: int = 0  # of which high or critical
    too_big: int = 0  # files over max_file_bytes, not scanned
    timed_out: bool = False  # the time budget stopped the run
    unchecked: int = 0  # files not scanned because of the time budget
    budget_s: float = 0.0
    demoted: int = 0  # findings an exception demoted to the verifier
    long_line_files: int = 0  # files with a changed line over MAX_LINE_CHARS not scanned

    @property
    def not_checked(self) -> int:
        """Files the rules did not read in full (time budget, size limit, or
        a changed line too long to scan outside a migration)."""
        return self.unchecked + self.too_big + self.long_line_files

    def escalate_with_model(self, high: int, other: int) -> MoneyRisk:
        """Fold the money specialist's posted findings into the level."""
        level: RiskLevel = self.level
        if high:
            level = "high"
        elif other and level == "none":
            level = "low"
        return replace(self, level=level, reasons=list(self.reasons), model_findings=high + other)

    @property
    def potential_level(self) -> RiskLevel:
        """The level if the verifier confirmed every candidate (the eval's
        measure of the rules alone, which run without model calls)."""
        return "high" if self.candidate_high else self.level

    def line(self, *, verifier: bool = True) -> str:
        """The summary line, e.g. '**Money/data risk: HIGH** · 2 finding(s): ...'.

        Trusted layout text: rule titles go through `one_line()` and PR paths
        through `code_span()`, so a path with backticks or `@team` in it can
        neither break out of its code span nor ping anyone.
        """
        if self.level == "incomplete":
            head = f"**Money/data risk: INCOMPLETE ({self.not_checked} file(s) not checked)**"
        else:
            head = f"**Money/data risk: {self.level.upper()}**"
        n = self.high + self.other
        if n:
            shown = "; ".join(self.reasons[:3])
            more = f" (+{len(self.reasons) - 3} more)" if len(self.reasons) > 3 else ""
            head += f" · {n} money/data finding(s) on changed lines: {shown}{more}."
        elif not self.candidates and not self.model_findings:
            if self.level == "none":
                head += " · no payment, money or migration code changed."
            elif self.level == "incomplete":
                head += " · no rule fired on the files that were checked."
            else:
                head += " · money or schema code changed; no rule fired."
        else:
            head += " ·"
        if self.candidates:
            head += (
                f" {self.candidates} possible money/data issue(s) from lower-confidence"
                " rules went to the verifier."
                if verifier
                else f" {self.candidates} possible money/data issue(s) from lower-confidence"
                " rules were shown to the reviewer as hints, not posted on their own."
            )
        if self.model_findings:
            head += f" The money review confirmed {self.model_findings} finding(s)."
        elif self.candidates and verifier:
            head += " None confirmed."
        if self.too_big:
            head += f" {self.too_big} file(s) over the size limit were not checked."
        if self.long_line_files:
            head += (
                f" {self.long_line_files} file(s) have changed lines over"
                f" {MAX_LINE_CHARS} characters that were not checked."
            )
        if self.timed_out:
            head += (
                f" Stopped at the {self.budget_s:g} s time budget;"
                f" {self.unchecked} file(s) not checked."
            )
        return head

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "high": self.high,
            "other": self.other,
            "reasons": self.reasons,
            "relevant_files": self.relevant_files[:20],
            "model_findings": self.model_findings,
            "candidates": self.candidates,
            "candidate_high": self.candidate_high,
            "too_big": self.too_big,
            "timed_out": self.timed_out,
            "unchecked": self.unchecked,
            "demoted": self.demoted,
            "long_line_files": self.long_line_files,
        }


@dataclass
class MoneyGuardResult:
    run: ToolRun
    findings: list[StaticFinding]
    risk: MoneyRisk

    @property
    def relevant(self) -> bool:
        return self.risk.level != "none"


def new_side_text(fdiff: FileDiff) -> str:
    """Best-effort head text from the patch alone (unknown lines are blank).

    Used when the head file cannot be fetched: line numbers stay exact, the
    whole-file conditions only see the hunks.
    """
    numbered: dict[int, str] = {}
    for hunk in fdiff.hunks:
        n = hunk.new_start
        for raw in _hunk_body(fdiff.raw, hunk.header):
            if raw.startswith("-") or raw.startswith("\\"):
                continue
            numbered[n] = raw[1:] if raw[:1] in ("+", " ") else raw
            n += 1
    if not numbered:
        return ""
    return "\n".join(numbered.get(i, "") for i in range(1, max(numbered) + 1))


def _hunk_body(patch: str, header: str) -> list[str]:
    lines = patch.splitlines()
    try:
        start = lines.index(header) + 1
    except ValueError:
        return []
    body: list[str] = []
    for raw in lines[start:]:
        if raw.startswith("@@"):
            break
        body.append(raw)
    return body


_DEMOTED_SEVERITY = {
    FindingSeverity.critical: FindingSeverity.medium,
    FindingSeverity.high: FindingSeverity.medium,
}


def _to_finding(path: str, hit: Hit, version: str) -> StaticFinding:
    """The hit as a StaticFinding; a demoted hit (`extra["demoted"]`) is
    MEDIUM severity and confidence, so it goes through the verifier."""
    r = hit.rule
    message = f"{r.message}\n\nFix: {r.fix}"
    severity, confidence = r.severity, r.confidence
    demoted = hit.extra.get("demoted")
    if demoted:
        severity = _DEMOTED_SEVERITY.get(severity, severity)
        confidence = "MEDIUM" if confidence == "HIGH" else confidence
        message = f"{message}\n\nDemoted to the verifier: {demoted}"
    return StaticFinding(
        tool=TOOL,
        tool_version=version,
        rule_id=r.id,
        title=r.title,
        message=message,
        severity=severity,
        category=r.category,
        file_path=path,
        line_start=hit.line,
        line_end=hit.end_line,
        cwe=list(r.cwe),
        confidence=confidence,
        evidence=[hit.snippet] if hit.snippet else [],
    )


def _dirname(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def repo_mentions(
    path: str,
    obj: DbObject,
    *,
    list_dir: Callable[[str], list[str]] | None,
    fetch: Callable[[str], str] | None,
    migration_paths: re.Pattern[str],
    deadline: float,
    clock: Callable[[], float],
    listings: dict[str, list[str] | None],
    texts: dict[str, str | None],
    max_folders: int = MAX_REPO_FOLDERS,
) -> bool | None:
    """Whether another migration next to `path` names `obj` (so the object
    may have existed before this PR). None when that cannot be known (no
    listing, a failed fetch, too many files or folders, the deadline, a
    folder-per-migration layout such as Prisma): no demotion.

    When `path` itself is a migration by content only (its path does not
    match `migration_paths`), its siblings cannot be told apart by path, so
    EVERY other file of the folder is read (review round 5).

    The clock is checked before every listing and every read, so at most one
    call (2 s in production) runs past the deadline."""
    if list_dir is None or fetch is None:
        return None
    if _FOLDER_PER_MIGRATION.search(path):
        return None
    folder = _dirname(path)
    if folder not in listings:
        if len(listings) >= max_folders or clock() > deadline:
            return None
        try:
            listings[folder] = list(list_dir(folder))
        except Exception:  # noqa: BLE001 - unknown means no demotion
            listings[folder] = None
    listing = listings[folder]
    if listing is None:
        return None
    by_path = bool(migration_paths.search(path))
    others = [p for p in listing if p != path and (migration_paths.search(p) or not by_path)]
    if len(others) > MAX_REPO_MIGRATIONS:
        return None
    for other in others:
        if clock() > deadline:
            return None
        if other not in texts:
            try:
                texts[other] = fetch(other)
            except Exception:  # noqa: BLE001 - unknown means no demotion
                texts[other] = None
        text = texts[other]
        if text is None:
            return None
        if mentions(text[:DEFAULT_MAX_FILE_BYTES], obj):
            return True
    return False


def needs_verifier(f: StaticFinding) -> bool:
    """A money-guard finding of a rule below HIGH confidence: a candidate for
    the verifier, never posted as an authoritative static finding."""
    return f.needs_verifier


def reason_label(f: StaticFinding) -> str:
    """'Title (`path:line`)' built safely from a PR path."""
    return f"{one_line(f.title, 120)} ({code_span(f'{f.file_path}:{f.line_start}', 160)})"


def grade(findings: list[StaticFinding], relevant_files: list[str]) -> MoneyRisk:
    reportable = [f for f in findings if f.reportable]
    trusted = [f for f in reportable if not needs_verifier(f)]
    trusted.sort(key=lambda f: (0 if f.severity in _HIGH else 1, f.file_path, f.line_start))
    high = sum(1 for f in trusted if f.severity in _HIGH)
    other = len(trusted) - high
    candidates = len(reportable) - len(trusted)
    candidate_high = sum(1 for f in reportable if needs_verifier(f) and f.severity in _HIGH)
    reasons: list[str] = []
    for f in trusted:
        label = reason_label(f)
        if label not in reasons:
            reasons.append(label)
    level: RiskLevel = (
        "high" if high else ("low" if other or candidates or relevant_files else "none")
    )
    return MoneyRisk(
        level=level,
        high=high,
        other=other,
        reasons=reasons,
        relevant_files=relevant_files,
        candidates=candidates,
        candidate_high=candidate_high,
    )


# a file with no rule by path whose head text is read anyway, because it may be
# a migration by content (Liquibase changelogs); other files are judged on
# the patch text alone
_MARKER_ONLY_EXT = re.compile(r"\.(xml|ya?ml|json)$", re.I)


def _is_migration(fdiff: FileDiff, ruleset: RuleSet) -> bool:
    """A migration by path, or by a content marker in the patch's new side
    (the head file is not fetched yet; `run_moneyguard` checks it again on
    the full text)."""
    return ruleset.is_migration(fdiff.new_path, new_side_text(fdiff))


def is_money_relevant(fdiff: FileDiff, ruleset: RuleSet) -> bool:
    if _is_migration(fdiff, ruleset):
        return True
    if _DOCS_PATH.search(fdiff.new_path):
        return False
    if _MONEY_WORDS.search(fdiff.new_path):
        return True
    return any(_MONEY_WORDS.search(text) for _, text in fdiff.changed_texts)


def _should_scan(fdiff: FileDiff, ruleset: RuleSet) -> bool:
    """Every file the chunker reviews, plus migrations and money files a rule
    applies to even when the chunker skips them (generated marker, very long
    lines, vendored path, ...): `skip_reason` must never hide a drop or a
    money bug. A lockfile, or a skipped file no rule applies to, is left out:
    nothing could fire there."""
    reason = skip_reason(fdiff.new_path, fdiff.raw)
    if reason is None or ruleset.is_migration(fdiff.new_path):
        return True
    # a lockfile is never a migration, whatever text it holds
    if reason == "lockfile":
        return False
    if _is_migration(fdiff, ruleset):
        return True
    return any(r.applies_to(fdiff.new_path) for r in ruleset.rules) and is_money_relevant(
        fdiff, ruleset
    )


def _rules_apply(path: str, ruleset: RuleSet, is_migration: bool) -> bool:
    return any(r.applies_to(path, is_migration=is_migration) for r in ruleset.rules)


def run_moneyguard(
    files: list[FileDiff],
    fetch: Callable[[str], str] | None = None,
    *,
    ruleset: RuleSet | None = None,
    time_budget_s: float = DEFAULT_TIME_BUDGET_S,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    clock: Callable[[], float] = time.monotonic,
    list_dir: Callable[[str], list[str]] | None = None,
    fetch_repo: Callable[[str], str] | None = None,
    max_repo_folders: int = MAX_REPO_FOLDERS,
) -> MoneyGuardResult:
    """Run every money rule on the changed lines of the PR's files.

    Stops cleanly at `time_budget_s` (findings so far are kept, the risk
    level is "incomplete" and the tool run says how many files were not
    checked). `list_dir(folder)` lists the file paths of one repo folder at
    the PR head; without it no same-migration demotion happens (the repo
    check cannot run, so the hit stays HIGH). `fetch_repo` reads those other
    migrations (default: `fetch`); the repo check shares the time budget and
    lists at most `max_repo_folders` folders (past it, or past the deadline,
    the hit stays HIGH).
    """
    started = clock()
    deadline = started + max(0.0, time_budget_s)
    rs = ruleset or load_rules()
    scanned: list[tuple[str, list[str], list[Hit]]] = []
    created = CreatedObjects()
    relevant: list[str] = []
    too_big = 0
    long_line_files = 0
    timed_out = False
    todo = [f for f in files if f.status != "removed" and f.hunks and _should_scan(f, rs)]
    # migrations first, then money files, then the rest (stable within each)
    migration = {id(f): _is_migration(f, rs) for f in todo}
    money = {id(f): migration[id(f)] or is_money_relevant(f, rs) for f in todo}
    todo.sort(key=lambda f: 0 if migration[id(f)] else (1 if money[id(f)] else 2))
    done = 0
    for fdiff in todo:
        if clock() > deadline:
            timed_out = True
            break
        is_mig = migration[id(fdiff)]
        may_be_marked = fetch is not None and bool(_MARKER_ONLY_EXT.search(fdiff.new_path))
        if not _rules_apply(fdiff.new_path, rs, is_mig) and not may_be_marked:
            if money[id(fdiff)]:
                relevant.append(fdiff.new_path)
            done += 1
            continue
        text = ""
        if fetch is not None:
            try:
                text = fetch(fdiff.new_path)
            except Exception:  # noqa: BLE001 - a missing head file falls back to the patch
                text = ""
        if not text:
            text = new_side_text(fdiff)
        # a marker outside the patch's hunks still makes the file a migration
        is_mig = is_mig or rs.is_migration(fdiff.new_path, text)
        if money[id(fdiff)] or is_mig:
            relevant.append(fdiff.new_path)
        if not _rules_apply(fdiff.new_path, rs, is_mig):
            done += 1
            continue
        if len(text.encode("utf-8", "ignore")) > max_file_bytes:
            too_big += 1
            done += 1
            continue
        changed = fdiff.all_changed_new_lines()
        if is_mig:
            created.add_from(fdiff.new_path, text, changed, deadline=deadline)
        long_lines: list[int] = []
        try:
            hits = scan_text(
                fdiff.new_path,
                text,
                changed,
                rs,
                deadline=deadline,
                max_file_chars=max_file_bytes,
                long_lines=long_lines,
                is_migration=is_mig,
            )
        except ScanTimeout as stop:
            hits = stop.hits
            timed_out = True
        if long_lines:
            long_line_files += 1
        if hits:
            scanned.append((fdiff.new_path, text.splitlines(), hits))
        if timed_out:
            break
        done += 1
    # a table or column the same migration created just before is DEMOTED
    # (never dropped) when no other migration in the repo names it
    listings: dict[str, list[str] | None] = {}
    texts: dict[str, str | None] = {}
    for path, lines, hits in scanned:
        for h in hits:
            if h.extra.get("demoted"):
                continue
            obj = created.candidate(h, path, lines)
            if obj is None:
                continue
            seen = repo_mentions(
                path,
                obj,
                list_dir=list_dir,
                fetch=fetch_repo or fetch,
                migration_paths=rs.migration_paths,
                deadline=deadline,
                clock=clock,
                listings=listings,
                texts=texts,
                max_folders=max_repo_folders,
            )
            if seen is False:
                h.extra["demoted"] = (
                    "the same migration creates this "
                    + ("table" if obj.column is None else "column")
                    + " a few lines earlier and no other migration in the repo names it,"
                    " so it may hold no production data. Check it is not a drop and re-create"
                    " of a live object."
                )
    raw = [_to_finding(path, h, rs.version) for path, lines, hits in scanned for h in hits]
    placed = place_in_diff(raw, files)
    unchecked = len(todo) - done
    errors = []
    if timed_out:
        errors.append(f"time budget {time_budget_s:g}s reached; {unchecked} file(s) not checked")
    if too_big:
        errors.append(f"{too_big} file(s) over {max_file_bytes} bytes skipped")
    if long_line_files:
        errors.append(
            f"{long_line_files} file(s) with changed lines over {MAX_LINE_CHARS} chars not checked"
        )
    run = ToolRun(
        tool=TOOL,
        status="ok",
        version=rs.version,
        duration_s=clock() - started,
        raw_findings=len(raw),
        error="; ".join(errors),
    )
    risk = grade(placed, relevant)
    risk.too_big = too_big
    risk.long_line_files = long_line_files
    risk.timed_out = timed_out
    risk.unchecked = unchecked
    risk.budget_s = time_budget_s
    risk.demoted = sum(1 for path, _, hits in scanned for h in hits if h.extra.get("demoted"))
    if risk.not_checked and risk.level != "high":
        risk.level = "incomplete"
    return MoneyGuardResult(run=run, findings=placed, risk=risk)
