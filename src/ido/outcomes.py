"""Acceptance tracking: what happened to every finding Ido posted.

Outcomes (one per finding posted inline on a pull request):

  accepted   a human marked it RESOLVED (resolution workflow)
  dismissed  a human DISMISSED it (with a reason)
  rejected   a human marked it FALSE_POSITIVE (with a reason)
  fixed      a later push changed the flagged code AND the full review of that
             push did not report the finding again, and no human decided otherwise
  ignored    the pull request was merged or closed while the finding was open
             and nobody decided anything
  open       none of the above (yet)

Precedence: a human decision always wins (it is explicit); then what Ido
observed (`fixed`, `ignored`); otherwise `open`. A reopened finding (REOPENED)
falls back to what Ido observed.

How "fixed" is decided (zero model calls, deterministic, conservative: a missed
"fixed" is better than a wrong one, because a wrong one inflates the rate):
  1. Ido reads the file at the commit the finding was posted on and keeps the
     flagged lines (`line_start` to `line_end`, at most MAX_BLOCK_LINES) as a
     *code stream*: comments dropped (by file extension: `#` for Python and
     shell, `//` and `/* */` for C-like languages, `--` for SQL and Lua,
     `<!-- -->` for markup; none for an unknown type), ALL whitespace
     removed, quotes unified, commas and semicolons dropped. A pure formatting
     change (re-indent, re-wrap, a whole-file formatter run, quote style,
     trailing commas, an added comment) therefore never looks like a change.
     A stream shorter than MIN_BLOCK_CHARS is not tracked: only a human can
     close such a finding.
  2. Only after a push whose review was really run and posted (status
     `posted`, not degraded to static-only or partial): skipped reviews (pause,
     kill switch, `.ido.yml` disabled, duplicate) and degraded ones could not
     have reported the finding again, so they judge nothing.
  3. Ido reads the same file at the new head commit (by SHA, so force pushes
     and rebases are judged on the code really there) and looks for the stream
     anywhere in the file's stream. Moved code is still present (not fixed).
  4. A file missing at the new head counts as fixed ONLY if GitHub's compare of
     the two commits succeeds and lists the file as `removed`; a `renamed`
     file is followed to its new name; anything else is unknown.
  5. If that review reported the finding again (`ido.verify.repeats`,
     `repeat_of_open` naming this finding), it is not fixed.
  6. Recomputed on every push: code that comes back or a finding reported
     again turns `fixed` back into `open` (or `ignored` on a closed PR).
  Any read error, an empty answer (files too large for the contents API) or
  the per-push budget (MAX_FETCHES GitHub calls) leaves the finding unchanged.

Locking: every GitHub call happens before anything is written; the write step
locks the pull request row first, then the outcome rows (the close webhook takes
the same locks in the same order), and is short.

How "ignored" is decided: the `pull_request` `closed` webhook (merged or not)
marks every posted finding that is not `fixed` as ignored (the merge flag is
kept as evidence); `reopened` turns `ignored` back into `open`.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.db.models import Finding, GateCheck, PullRequest, Repository, Review, ReviewStatus
from ido.db.models_human import FindingStatus
from ido.db.models_outcomes import FindingOutcome, ObservedOutcome

logger = logging.getLogger("ido.outcomes")

ACTOR = "ido-worker"
MAX_BLOCK_LINES = 40  # a longer flagged range is tracked by its first 40 lines
MIN_BLOCK_CHARS = 8  # "}" or "return" alone proves nothing
MAX_ANCHOR_TEXT = 8000
MAX_FINDINGS = 500  # same bound as the repeat lookup
MAX_FETCHES = 40  # GitHub calls per observation (file reads and compares)

HUMAN_OUTCOME = {
    FindingStatus.resolved.value: "accepted",
    FindingStatus.dismissed.value: "dismissed",
    FindingStatus.false_positive.value: "rejected",
}
OUTCOMES = ("open", "fixed", "accepted", "dismissed", "rejected", "ignored")


class _FileReader(Protocol):
    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str: ...

    def compare_commits(self, repo_full_name: str, base: str, head: str) -> dict: ...


def effective_outcome(human_status: str | None, observed: str | None) -> str:
    """The one outcome reported for a finding (human decision first)."""
    if human_status in HUMAN_OUTCOME:
        return HUMAN_OUTCOME[human_status]
    if observed in (ObservedOutcome.fixed.value, ObservedOutcome.ignored.value):
        return str(observed)
    return "open"


# --- the flagged code -------------------------------------------------------------

_WS = re.compile(r"\s+")
_DROP = str.maketrans({"'": '"', "`": '"', ",": None, ";": None})


@dataclass(frozen=True)
class _Comments:
    """How one language family writes comments."""

    line: tuple[str, ...] = ()  # a line starting with one of these is a comment
    trailing: re.Pattern[str] | None = None  # removes a comment after code
    block: tuple[str, str] | None = None  # (open, close) of a block comment


_HASH = _Comments(line=("#",), trailing=re.compile(r"\s#.*$"))
_C = _Comments(line=("//",), trailing=re.compile(r"\s//.*$"), block=("/*", "*/"))
_PHP = _Comments(line=("//", "#"), trailing=re.compile(r"\s(//|#).*$"), block=("/*", "*/"))
_DASH = _Comments(line=("--",), trailing=re.compile(r"\s--.*$"), block=("/*", "*/"))
_LUA = _Comments(line=("--",), trailing=re.compile(r"\s--.*$"))
_MARKUP = _Comments(block=("<!--", "-->"))
_NONE = _Comments()

_BY_EXTENSION: dict[str, _Comments] = {
    **dict.fromkeys(
        ("py", "pyi", "rb", "sh", "bash", "zsh", "yml", "yaml", "toml", "pl", "r", "ex", "exs"),
        _HASH,
    ),
    **dict.fromkeys(
        (
            "c",
            "h",
            "cc",
            "cpp",
            "cxx",
            "hpp",
            "java",
            "js",
            "jsx",
            "mjs",
            "cjs",
            "ts",
            "tsx",
            "go",
            "rs",
            "cs",
            "kt",
            "kts",
            "swift",
            "scala",
            "dart",
            "groovy",
        ),
        _C,
    ),
    "php": _PHP,
    "sql": _DASH,
    "lua": _LUA,
    "hs": _LUA,
    **dict.fromkeys(("html", "htm", "xml", "vue", "svelte"), _MARKUP),
}


def _comments_for(path: str) -> _Comments:
    """Comment rules by file extension. An unknown type strips no comments
    (only whitespace, quotes, commas and semicolons are normalised)."""
    name = path.rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return _BY_EXTENSION.get(ext, _NONE)


def _stream_lines(lines: list[str], path: str = "") -> list[str]:
    """Each line as formatting-free code ("" for a comment or blank line).
    Block comments are tracked across the whole file, so a flagged range that
    starts inside one is read the same way on both commits."""
    rules = _comments_for(path)
    out: list[str] = []
    in_block = False
    for line in lines:
        text = line
        if rules.block is not None:
            opener, closer = rules.block
            kept = ""
            rest = text
            while rest:
                if in_block:
                    end = rest.find(closer)
                    if end < 0:
                        rest = ""
                    else:
                        rest = rest[end + len(closer) :]
                        in_block = False
                else:
                    start = rest.find(opener)
                    if start < 0:
                        kept += rest
                        rest = ""
                    else:
                        kept += rest[:start] + " "
                        rest = rest[start + len(opener) :]
                        in_block = True
            text = kept
        stripped = text.strip()
        if rules.line and stripped.startswith(rules.line):
            out.append("")
            continue
        if rules.trailing is not None:
            text = rules.trailing.sub("", text)
        out.append(_WS.sub("", text).translate(_DROP))
    return out


def code_stream(lines: list[str], path: str = "") -> str:
    """Lines as one formatting-free stream (see the module docstring, rule 1).
    The same function runs on both sides, so anything it erases can only make
    old code look present (never fixed)."""
    return "".join(_stream_lines(lines, path))


def flagged_block(text: str, line_start: int, line_end: int, path: str = "") -> str:
    """The flagged lines of `text` as a code stream, or "" when there is
    nothing distinctive to track (out of range, blank, comments, too short)."""
    if line_start < 1 or line_end < line_start:
        return ""
    lines = text.splitlines()
    if line_start > len(lines):
        return ""
    end = min(line_end, len(lines), line_start + MAX_BLOCK_LINES - 1)
    block = "".join(_stream_lines(lines, path)[line_start - 1 : end])
    if len(block) < MIN_BLOCK_CHARS or len(block) > MAX_ANCHOR_TEXT:
        return ""
    return block


def block_present(block: str, text: str, path: str = "") -> bool:
    """True if the flagged code still appears anywhere in `text`."""
    return block in code_stream(text.splitlines(), path)


# --- GitHub reads (all before any write) -------------------------------------------


class _Files:
    """File reads by (path, sha) and commit compares, cached, with one hard
    budget of GitHub calls per observation."""

    def __init__(self, github: _FileReader, repo: str) -> None:
        self.github = github
        self.repo = repo
        self.fetches = 0
        self._cache: dict[tuple[str, str], str | None | bool] = {}
        self._compares: dict[tuple[str, str], dict[str, tuple[str, str]] | None] = {}

    def read(self, path: str, sha: str) -> str | None | bool:
        """Text; False = the file does not exist at `sha` (404); None = unknown."""
        from ido.github.client import GitHubError

        key = (path, sha)
        if key in self._cache:
            return self._cache[key]
        if self.fetches >= MAX_FETCHES:
            return None  # not cached: a later observation will try again
        self.fetches += 1
        value: str | None | bool
        try:
            value = self.github.get_file_contents(self.repo, path, ref=sha)
        except GitHubError as exc:
            value = False if exc.status == 404 else None
        except Exception:  # noqa: BLE001 - unknown is safe; never break the job
            logger.warning("outcomes: could not read %s@%s", path, sha[:12], exc_info=True)
            value = None
        self._cache[key] = value
        return value

    def change_of(self, path: str, base: str, head: str) -> tuple[str, str] | None:
        """(status, new name) of `path` between two commits per GitHub's compare,
        or None when unknown (call failed, budget used, file not listed)."""
        key = (base, head)
        if key not in self._compares:
            if self.fetches >= MAX_FETCHES:
                return None
            self.fetches += 1
            listed: dict[str, tuple[str, str]] = {}
            changes: dict[str, tuple[str, str]] | None = listed
            try:
                data = self.github.compare_commits(self.repo, base, head)
                for item in data.get("files") or []:
                    name = str(item.get("filename") or "")
                    status = str(item.get("status") or "")
                    prev = str(item.get("previous_filename") or "")
                    if status == "renamed" and prev:
                        listed[prev] = ("renamed", name)
                    elif name:
                        listed[name] = (status, name)
            except Exception:  # noqa: BLE001 - unknown is safe
                logger.warning("outcomes: compare %s...%s failed", base[:12], head[:12])
                changes = None
            self._compares[key] = changes
        found = self._compares[key]
        return None if found is None else found.get(path)


@dataclass
class _Judgement:
    fixed: bool
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


def _judge(
    files: _Files, f: Finding, posted_sha: str, anchor: str, commit_sha: str
) -> _Judgement | None:
    """Is the flagged code gone at `commit_sha`? None = unknown (no change)."""
    path = f.file_path
    text = files.read(path, commit_sha)
    if text is False:
        change = files.change_of(path, posted_sha, commit_sha)
        if change is None:
            return None
        status, new_name = change
        if status == "removed":
            return _Judgement(True, f"file removed by {commit_sha[:12]}", {"path": path})
        if status != "renamed" or not new_name or new_name == path:
            return None
        path = new_name
        text = files.read(path, commit_sha)
        if text is False:
            return None
    if text is None or text == "":
        # unknown, or a file too large for the contents API (no content)
        return None
    fixed = not block_present(anchor, str(text), path)
    reason = (
        f"flagged code changed by {commit_sha[:12]}"
        if fixed
        else f"flagged code still present at {commit_sha[:12]}"
    )
    return _Judgement(fixed, reason, {"path": path} if path != f.file_path else {})


# --- queries -----------------------------------------------------------------------


def _posted(session: Session, pull_request_id: int) -> list[tuple[Finding, str]]:
    """(finding, commit it was posted on) for every finding Ido posted inline
    on this pull request, newest first, bounded."""
    rows = session.execute(
        select(Finding, Review.commit_sha)
        .join(Review, Finding.review_id == Review.id)
        .where(
            Review.pull_request_id == pull_request_id,
            Review.status == ReviewStatus.posted.value,
            Finding.comment_id.is_not(None),
        )
        .order_by(Finding.id.desc())
        .limit(MAX_FINDINGS)
    ).all()
    return [(f, str(sha or "")) for f, sha in rows]


def _rows(
    session: Session, finding_ids: list[int], *, lock: bool = False
) -> dict[int, FindingOutcome]:
    if not finding_ids:
        return {}
    q = select(FindingOutcome).where(FindingOutcome.finding_id.in_(finding_ids))
    if lock:
        q = q.order_by(FindingOutcome.finding_id).with_for_update()
    return {r.finding_id: r for r in session.scalars(q)}


def _lock_pr_state(session: Session, pull_request_id: int) -> str:
    """The pull request's current state, row locked until the caller commits.
    Taken first by both writers (review job, close webhook): one lock order."""
    state = session.scalar(
        select(PullRequest.state).where(PullRequest.id == pull_request_id).with_for_update()
    )
    return str(state or "open")


def _reported_again(session: Session, job_id: uuid.UUID) -> set[int]:
    """Earlier findings the review of this job reported again (repeat checks)."""
    out: set[int] = set()
    for detail in session.scalars(
        select(GateCheck.detail)
        .join(Finding, Finding.id == GateCheck.finding_id)
        .join(Review, Review.id == Finding.review_id)
        .where(Review.review_job_id == job_id, GateCheck.check_name == "repeat_of_open")
    ):
        earlier = (detail or {}).get("earlier_finding_id")
        if isinstance(earlier, int) or (isinstance(earlier, str) and earlier.isdigit()):
            out.add(int(earlier))
    return out


def _set(row: FindingOutcome, outcome: str, reason: str, sha: str, detail: dict[str, Any]) -> bool:
    if row.outcome == outcome and row.observed_sha == sha and row.reason == reason:
        return False
    row.outcome = outcome
    row.reason = reason[:500]
    row.observed_sha = sha
    row.detail = detail
    return True


# --- after a review job (a push) ---------------------------------------------------


def _review_of_job(session: Session, job_id: uuid.UUID) -> Review | None:
    return session.scalar(
        select(Review)
        .where(Review.review_job_id == job_id, Review.status == ReviewStatus.posted.value)
        .order_by(Review.id.desc())
        .limit(1)
    )


def observe_after_review(
    session: Session,
    github: _FileReader,
    *,
    job_id: uuid.UUID,
    commit_sha: str,
    pull_request: PullRequest,
    repository: Repository,
) -> dict[str, int]:
    """Update the observed outcome of this pull request's posted findings after
    the review job for `commit_sha` finished. GitHub reads only, no model calls.
    Flushes only (the caller commits) and treats any exception as non-fatal."""
    counts = {"tracked": 0, "fixed": 0, "reopened": 0, "unknown": 0, "skipped": 0}
    if not commit_sha:
        return counts
    review = _review_of_job(session, job_id)
    if review is None:
        counts["skipped"] = 1  # skipped / failed review: it judged nothing
        return counts
    judge = not (review.models or {}).get("degraded")
    posted = _posted(session, pull_request.id)
    if not posted:
        return counts

    # -- phase 1: reads only (no row is written or locked while GitHub answers)
    existing = _rows(session, [f.id for f, _ in posted])
    files = _Files(github, repository.full_name)
    snapshots: dict[int, str] = {}
    for f, sha in posted:
        row = existing.get(f.id)
        if row is not None and row.anchor_text is not None:
            continue
        posted_sha = f.anchor_sha or sha
        text = files.read(f.file_path, posted_sha) if posted_sha else False
        if text is None:
            continue  # unknown: try again on the next push
        snapshots[f.id] = (
            flagged_block(text, int(f.line_start), int(f.line_end), f.file_path)
            if isinstance(text, str)
            else ""
        )
        if snapshots[f.id]:
            counts["tracked"] += 1
    judgements: dict[int, _Judgement] = {}
    if judge:
        again = _reported_again(session, job_id)
        for f, sha in posted:
            if commit_sha in (sha, f.anchor_sha):
                continue  # posted (or re-anchored) on this very commit
            row = existing.get(f.id)
            anchor = snapshots.get(f.id) or (row.anchor_text if row is not None else None)
            if not anchor:
                continue  # nothing distinctive to track (or not captured yet)
            if f.id in again:
                judgements[f.id] = _Judgement(False, f"reported again on {commit_sha[:12]}")
                continue
            j = _judge(files, f, f.anchor_sha or sha, anchor, commit_sha)
            if j is None:
                counts["unknown"] += 1
            else:
                judgements[f.id] = j

    # -- phase 2: one short write step, PR row then outcome rows locked
    state = _lock_pr_state(session, pull_request.id)
    rows = _rows(session, [f.id for f, _ in posted], lock=True)
    for f, _sha in posted:
        if f.id not in snapshots and f.id not in judgements:
            continue
        row = rows.get(f.id)
        if row is None:
            row = FindingOutcome(finding_id=f.id, outcome=ObservedOutcome.open.value)
            session.add(row)
        if f.id in snapshots and row.anchor_text is None:
            row.anchor_text = snapshots[f.id]
        j = judgements.get(f.id)
        if j is None:
            continue
        if j.fixed:
            if _set(
                row,
                ObservedOutcome.fixed.value,
                j.reason,
                commit_sha,
                {"commit": commit_sha, "rule": "code_changed", **j.detail},
            ):
                counts["fixed"] += 1
        elif row.outcome == ObservedOutcome.fixed.value:
            back = (
                ObservedOutcome.ignored.value if state == "closed" else ObservedOutcome.open.value
            )
            _set(row, back, j.reason, commit_sha, {"commit": commit_sha, "rule": "back"})
            counts["reopened"] += 1
    if counts["fixed"] or counts["reopened"]:
        from ido.audit.service import audit

        audit(
            session,
            actor=ACTOR,
            action="outcomes_observed",
            entity_type="pull_request",
            entity_id=pull_request.id,
            job_id=job_id,
            payload={"commit_sha": commit_sha, **counts},
        )
    session.flush()
    return counts


# --- pull request closed / reopened (webhook) ---------------------------------------


def on_pull_request_state(session: Session, payload: dict) -> dict[str, int] | None:
    """`closed` (merged or not): posted findings not fixed become `ignored`.
    `reopened`: `ignored` goes back to `open`. Database only; the caller
    commits. None when the action or the pull request is not ours."""
    action = payload.get("action")
    if action not in ("closed", "reopened"):
        return None
    pr_data = payload.get("pull_request") or {}
    repo_data = payload.get("repository") or {}
    repo_id = session.scalar(
        select(Repository.id).where(Repository.github_repo_id == repo_data.get("id"))
    )
    if repo_id is None:
        return None
    pr = session.scalar(
        select(PullRequest)
        .where(PullRequest.repository_id == repo_id, PullRequest.number == pr_data.get("number"))
        .with_for_update()  # same lock order as observe_after_review: PR row first
    )
    if pr is None:
        return None
    merged = bool(pr_data.get("merged"))
    pr.state = "closed" if action == "closed" else "open"
    posted = _posted(session, pr.id)
    rows = _rows(session, [f.id for f, _ in posted], lock=True)
    changed = 0
    for f, _sha in posted:
        row = rows.get(f.id)
        if action == "closed":
            if row is None:
                row = FindingOutcome(finding_id=f.id, outcome=ObservedOutcome.open.value)
                session.add(row)
            if row.outcome == ObservedOutcome.fixed.value:
                continue
            changed += _set(
                row,
                ObservedOutcome.ignored.value,
                "pull request merged with the finding open"
                if merged
                else "pull request closed with the finding open",
                str((pr_data.get("head") or {}).get("sha") or ""),
                {"merged": merged, "closed_at": pr_data.get("closed_at")},
            )
        elif row is not None and row.outcome == ObservedOutcome.ignored.value:
            changed += _set(row, ObservedOutcome.open.value, "pull request reopened", "", {})
    if changed:
        from ido.audit.service import audit

        audit(
            session,
            actor="ido-api",
            action="outcomes_ignored" if action == "closed" else "outcomes_reopened",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"findings": changed, "merged": merged, "action": action},
        )
    session.flush()
    return {"findings": changed}
