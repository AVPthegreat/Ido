"""Acceptance tracking: what happened to every finding Ido posted.

Outcomes (one per finding posted inline on a pull request):

  accepted   a human marked it RESOLVED (resolution workflow)
  dismissed  a human DISMISSED it (with a reason)
  rejected   a human marked it FALSE_POSITIVE (with a reason)
  fixed      a later push changed the flagged lines AND the review of that push
             did not report the finding again, and no human decided otherwise
  ignored    the pull request was merged or closed while the finding was open
             and nobody decided anything
  open       none of the above (yet)

Precedence: a human decision always wins (it is explicit); then what Ido
observed (`fixed`, `ignored`); otherwise `open`. A reopened finding (REOPENED)
falls back to what Ido observed.

How "fixed" is decided (zero model calls, deterministic, conservative):
  1. When a finding is first seen after posting, Ido reads the file at the
     commit it was posted on and keeps the flagged lines (`line_start` to
     `line_end`, at most MAX_BLOCK_LINES), whitespace-normalised, blank lines
     dropped. Lines with too little code to be distinctive (fewer than
     MIN_BLOCK_CHARS non-space characters in all) are not tracked: such a
     finding is never marked fixed by Ido, only by a human.
  2. After every later review job of the same pull request (a push), Ido reads
     the same file at the new head commit (by SHA, so force pushes and rebases
     are judged on the code that is really there) and looks for the flagged
     lines as one contiguous block anywhere in the file. Moved code is still
     present (not fixed). A deleted file has no flagged lines (fixed); a renamed
     file is followed to its new name.
  3. If that review reported the finding again (its candidate was suppressed by
     `ido.verify.repeats` with a `repeat_of_open` check naming this finding), it
     is not fixed, whatever the lines look like.
  4. The answer is recomputed on every push: code that comes back (a revert, a
     force push to an older commit) or a finding reported again turns `fixed`
     back into `open` (or `ignored` on a closed pull request).
  When a file cannot be read (network error, fetch budget used up) nothing
  changes: a missed "fixed" is better than a wrong one.

How "ignored" is decided: the `pull_request` `closed` webhook (merged or not)
marks every posted finding that is not `fixed` as ignored (the merge flag is
kept as evidence); `reopened` turns `ignored` back into `open`.
"""

from __future__ import annotations

import logging
import re
import uuid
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
MAX_FETCHES = 40  # file reads per observation (one per file and commit)

_WS = re.compile(r"\s+")

HUMAN_OUTCOME = {
    FindingStatus.resolved.value: "accepted",
    FindingStatus.dismissed.value: "dismissed",
    FindingStatus.false_positive.value: "rejected",
}
OUTCOMES = ("open", "fixed", "accepted", "dismissed", "rejected", "ignored")


class _FileReader(Protocol):
    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str: ...

    def get_pull_files(
        self, repo_full_name: str, number: int, *, max_pages: int = 10
    ) -> list[dict]: ...


def effective_outcome(human_status: str | None, observed: str | None) -> str:
    """The one outcome reported for a finding (human decision first)."""
    if human_status in HUMAN_OUTCOME:
        return HUMAN_OUTCOME[human_status]
    if observed in (ObservedOutcome.fixed.value, ObservedOutcome.ignored.value):
        return str(observed)
    return "open"


# --- the flagged lines ------------------------------------------------------------


def _norm_lines(lines: list[str]) -> list[str]:
    out = []
    for line in lines:
        n = _WS.sub(" ", line).strip()
        if n:
            out.append(n)
    return out


def flagged_block(text: str, line_start: int, line_end: int) -> str:
    """The normalised flagged lines of `text`, or "" when there is nothing
    distinctive to track (out of range, blank, or too short)."""
    if line_start < 1 or line_end < line_start:
        return ""
    lines = text.splitlines()
    if line_start > len(lines):
        return ""
    end = min(line_end, len(lines), line_start + MAX_BLOCK_LINES - 1)
    block = _norm_lines(lines[line_start - 1 : end])
    if sum(len(b.replace(" ", "")) for b in block) < MIN_BLOCK_CHARS:
        return ""
    joined = "\n".join(block)
    return joined if len(joined) <= MAX_ANCHOR_TEXT else ""


def block_present(block: str, text: str) -> bool:
    """True if the block's lines appear, contiguous and whole, in `text`."""
    haystack = "\n" + "\n".join(_norm_lines(text.splitlines())) + "\n"
    return ("\n" + block + "\n") in haystack


# --- reading files -----------------------------------------------------------------


class _Files:
    """File reads by (path, sha), cached, with a hard budget per observation."""

    def __init__(self, github: _FileReader, repo: str, pr_number: int) -> None:
        self.github = github
        self.repo = repo
        self.pr_number = pr_number
        self.fetches = 0
        self._cache: dict[tuple[str, str], str | None | bool] = {}
        self._renames: dict[str, str] | None = None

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

    def renamed_to(self, path: str) -> str | None:
        """The new name of `path` in the pull request, if it was renamed."""
        if self._renames is None:
            self._renames = {}
            try:
                for item in self.github.get_pull_files(self.repo, self.pr_number):
                    prev = item.get("previous_filename")
                    if prev and item.get("status") == "renamed":
                        self._renames[str(prev)] = str(item.get("filename") or "")
            except Exception:  # noqa: BLE001
                logger.warning("outcomes: could not list PR files", exc_info=True)
                self._renames = {}
                return None
        return self._renames.get(path) or None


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


def _rows(session: Session, finding_ids: list[int]) -> dict[int, FindingOutcome]:
    if not finding_ids:
        return {}
    return {
        r.finding_id: r
        for r in session.scalars(
            select(FindingOutcome).where(FindingOutcome.finding_id.in_(finding_ids))
        )
    }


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
    the review job for `commit_sha` finished. File reads only, no model calls.
    Flushes only (the caller commits) and treats any exception as non-fatal."""
    counts = {"tracked": 0, "fixed": 0, "reopened": 0, "unknown": 0}
    if not commit_sha:
        return counts
    posted = _posted(session, pull_request.id)
    if not posted:
        return counts
    rows = _rows(session, [f.id for f, _ in posted])
    for f, _sha in posted:
        if f.id not in rows:
            rows[f.id] = FindingOutcome(finding_id=f.id, outcome=ObservedOutcome.open.value)
            session.add(rows[f.id])
    files = _Files(github, repository.full_name, pull_request.number)

    # 1. capture the flagged lines at the commit each finding was posted on
    for f, sha in posted:
        row = rows[f.id]
        if row.anchor_text is not None:
            continue
        posted_sha = f.anchor_sha or sha
        text = files.read(f.file_path, posted_sha) if posted_sha else False
        if text is None:
            continue  # unknown: try again on the next push
        row.anchor_text = (
            flagged_block(text, int(f.line_start), int(f.line_end)) if isinstance(text, str) else ""
        )
        if row.anchor_text:
            counts["tracked"] += 1

    # 2. judge the findings posted on earlier commits against this commit
    again = _reported_again(session, job_id)
    closed = pull_request.state == "closed"
    for f, sha in posted:
        if commit_sha in (sha, f.anchor_sha):
            continue  # posted (or re-anchored) on this very commit
        row = rows[f.id]
        if not row.anchor_text:
            continue  # nothing distinctive to track (or not captured yet)
        if f.id in again:
            fixed, reason, detail = False, f"reported again on {commit_sha[:12]}", {}
        else:
            path = f.file_path
            text = files.read(path, commit_sha)
            if text is False:
                new_path = files.renamed_to(path)
                if new_path:
                    path = new_path
                    text = files.read(path, commit_sha)
            if text is None or text == "":
                # unknown, or a file too large for the contents API (it then
                # answers with no content): never guess "fixed"
                counts["unknown"] += 1
                continue
            if text is False:
                fixed, reason = True, f"file removed by {commit_sha[:12]}"
            else:
                fixed = not block_present(row.anchor_text, str(text))
                reason = (
                    f"flagged lines changed by {commit_sha[:12]}"
                    if fixed
                    else f"flagged lines still present at {commit_sha[:12]}"
                )
            detail = {"path": path} if path != f.file_path else {}
        if fixed:
            if _set(
                row,
                ObservedOutcome.fixed.value,
                reason,
                commit_sha,
                {"commit": commit_sha, "rule": "lines_changed", **detail},
            ):
                counts["fixed"] += 1
        elif row.outcome == ObservedOutcome.fixed.value:
            back = ObservedOutcome.ignored.value if closed else ObservedOutcome.open.value
            _set(row, back, reason, commit_sha, {"commit": commit_sha, "rule": "back"})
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
        select(PullRequest).where(
            PullRequest.repository_id == repo_id, PullRequest.number == pr_data.get("number")
        )
    )
    if pr is None:
        return None
    merged = bool(pr_data.get("merged"))
    pr.state = "closed" if action == "closed" else "open"
    posted = _posted(session, pr.id)
    rows = _rows(session, [f.id for f, _ in posted])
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
