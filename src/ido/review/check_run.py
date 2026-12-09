"""GitHub check run per review (APPROVAL P0-5): "Ido: 2 issues (1 high)" in the PR checks.

Off by default (`IDO_CHECK_RUN_ENABLED`): the GitHub App needs the
"Checks: read and write" permission (docs/DEPLOY.md). The conclusion is
`success` on a clean review, `failure` when a finding is at or above
`IDO_CHECK_RUN_FAIL_ON` (default `critical`), else `neutral`. A review that
did not fully run concludes `IDO_CHECK_INCOMPLETE_CONCLUSION` (default `failure`). A failed
check-run call never fails the review: it is audited and the review stands.

After the deferred proof job finishes, `update_check_run_with_proofs` edits
the SAME check run (PATCH with a new title and summary, e.g. "Ido: 2 issues,
1 proven"). It never re-runs the check and never sends a conclusion, so a
`failure` or `neutral` result stays exactly as first published. The id, title,
summary and finding count are kept in `review.models["check_run"]`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import Review, ReviewJob
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import sanitize_comment
from ido.review.poster import (
    CLEAN_LINE,
    DEGRADED_CLEAN_LINE,
    SEVERITY_DOT,
    SEVERITY_ORDER,
    Receipt,
    severity_counts,
    severity_of,
)
from ido.verify.gate import GatedFinding

logger = logging.getLogger(__name__)

CHECK_NAME = "Ido"
FAIL_ON_CHOICES = (*SEVERITY_ORDER, "never")
INCOMPLETE_CHOICES = ("failure", "neutral", "action_required")
INCOMPLETE_TITLE = "Ido: review incomplete"
MAX_ANNOTATIONS = 50  # GitHub's per-request limit
ACTOR = "ido-worker"  # same actor as the review pipeline


@dataclass
class CheckRun:
    title: str
    conclusion: str  # success | neutral | failure
    summary: str
    annotations: list[dict] = field(default_factory=list)

    def output(self) -> dict:
        out: dict = {"title": self.title, "summary": self.summary}
        if self.annotations:
            out["annotations"] = self.annotations
        return out


def _fail_rank(fail_on: str) -> int:
    """Index in SEVERITY_ORDER at or below which a finding fails the check; -1 = never."""
    fail_on = (fail_on or "critical").strip().lower()
    if fail_on not in FAIL_ON_CHOICES:
        raise ValueError(f"check_run_fail_on must be one of {list(FAIL_ON_CHOICES)}: {fail_on!r}")
    return -1 if fail_on == "never" else SEVERITY_ORDER.index(fail_on)


def check_title(counts: dict[str, int]) -> str:
    total = sum(counts.values())
    if not total:
        return "Ido: no issues"
    top = next(s for s in SEVERITY_ORDER if counts.get(s))
    noun = "issue" if total == 1 else "issues"
    return f"Ido: {total} {noun} ({counts[top]} {top})"


def proven_title(total: int, proven: int, *, incomplete: bool = False) -> str:
    """'Ido: 2 issues, 1 proven' (the check title once the proof job is done).
    An incomplete review keeps saying so: 'Ido: review incomplete, 2 issues, 1 proven'."""
    noun = "issue" if total == 1 else "issues"
    title = f"Ido: {total} {noun}, {proven} proven"
    return f"{INCOMPLETE_TITLE}, {title[5:]}" if incomplete else title


def proven_summary(summary: str, *, proven: int, tried: int) -> str:
    """The published summary with the proof result as its first line."""
    if proven:
        line = (
            f"**Proof tests: {proven} of {tried} proven.** Each proven finding's inline"
            " comment carries the failing test and the command to run it."
        )
    else:
        line = (
            f"**Proof tests: 0 of {tried} proven.** The findings stand as posted, without"
            " a failing test."
        )
    return f"{line}\n\n{summary}" if summary else line


def build_check_run(
    postable: list[GatedFinding],
    *,
    fail_on: str = "critical",
    receipt: Receipt | None = None,
    incomplete: bool = False,
    incomplete_conclusion: str = "failure",
) -> CheckRun:
    """``incomplete``: the AI stage did not fully run (model down, budget, too big,
    items dropped from the answer). Such a run never concludes ``success`` and
    never ``neutral`` unless configured: GitHub branch protection counts both as a
    pass, and a required Ido check must not let an unreviewed PR through (red team,
    docs/BREAK_REPORT.md). ``incomplete_conclusion`` is
    ``IDO_CHECK_INCOMPLETE_CONCLUSION`` (failure | neutral | action_required)."""
    if incomplete_conclusion not in INCOMPLETE_CHOICES:
        raise ValueError(
            f"check_incomplete_conclusion must be one of {list(INCOMPLETE_CHOICES)}: "
            f"{incomplete_conclusion!r}"
        )
    counts = severity_counts(postable)
    rank = _fail_rank(fail_on)
    if postable and rank >= 0 and any(counts[s] for s in SEVERITY_ORDER[: rank + 1]):
        conclusion = "failure"
    elif incomplete:
        conclusion = incomplete_conclusion
    elif not postable:
        conclusion = "success"
    else:
        conclusion = "neutral"

    if postable:
        lines = [
            "| Severity | Count |",
            "|:--|:-:|",
            *(f"| {SEVERITY_DOT[s]} {s} | {counts[s]} |" for s in SEVERITY_ORDER if counts[s]),
            "",
            "The findings are inline comments on the pull request.",
        ]
    else:
        lines = [DEGRADED_CLEAN_LINE if incomplete else CLEAN_LINE]
    policy = "never fails" if rank < 0 else f"fails on {SEVERITY_ORDER[rank]} and above"
    lines += ["", f"*Check policy: {policy} (`IDO_CHECK_RUN_FAIL_ON`).*"]
    if receipt is not None:
        lines += ["", f"*{receipt.line()}*"]

    annotations = []
    for g in postable[:MAX_ANNOTATIONS]:
        sev = severity_of(g)
        sev_rank = SEVERITY_ORDER.index(sev) if sev in SEVERITY_ORDER else len(SEVERITY_ORDER)
        if 0 <= sev_rank <= rank:
            level = "failure"
        elif sev == "low":
            level = "notice"
        else:
            level = "warning"
        annotations.append(
            {
                "path": g.draft.file_path,
                "start_line": g.draft.line_start,
                "end_line": g.draft.line_end,
                "annotation_level": level,
                "title": sanitize_comment(f"{sev}: {g.draft.title}", max_chars=255),
                "message": sanitize_comment(g.draft.description, max_chars=1000) or g.draft.title,
            }
        )
    return CheckRun(
        title=(
            (INCOMPLETE_TITLE + (f", {check_title(counts)[5:]}" if postable else ""))
            if incomplete
            else check_title(counts)
        ),
        conclusion=conclusion,
        summary="\n".join(lines),
        annotations=annotations,
    )


def publish_check_run(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    *,
    job: ReviewJob,
    repo_full_name: str,
    head_sha: str,
    postable: list[GatedFinding],
    receipt: Receipt | Callable[[], Receipt] | None,
    enabled: bool,
    fail_on: str,
    incomplete: bool = False,
    incomplete_conclusion: str = "failure",
    review: Review | None = None,
) -> dict | None:
    """Create the completed check run; None when off or when it could not be created.

    Never raises: it runs after the review is posted, and a failure here (a
    GitHub error such as a missing checks:write, a bad setting, a bug in the
    builder) must not fail the job, or an RQ retry would run the review again.
    The failure is logged and audited; the review stands. The caller commits
    the posted review BEFORE calling this, so the audit write cannot take the
    review record down with it either.
    """
    if not enabled:
        return None
    try:
        rcpt = receipt() if callable(receipt) else receipt
        check = build_check_run(
            postable,
            fail_on=fail_on,
            receipt=rcpt,
            incomplete=incomplete,
            incomplete_conclusion=incomplete_conclusion,
        )
        resp = github.create_check_run(
            repo_full_name,
            name=CHECK_NAME,
            head_sha=head_sha,
            conclusion=check.conclusion,
            output=check.output(),
            external_id=str(job.id),
        )
    except Exception as exc:  # noqa: BLE001 - see docstring: never fail a posted review
        status = exc.status if isinstance(exc, GitHubError) else None
        logger.warning(
            "check run not created for %s@%s: %s: %s",
            repo_full_name,
            head_sha,
            type(exc).__name__,
            exc,
        )
        _audit_safely(
            session,
            job,
            "check_run_failed",
            {"status": status, "error": type(exc).__name__, "commit_sha": head_sha},
        )
        return None
    if review is not None and resp.get("id"):
        try:
            review.models = {
                **(review.models or {}),
                "check_run": {
                    "id": int(resp["id"]),
                    "title": check.title,
                    "summary": check.summary,
                    "conclusion": check.conclusion,
                    "total": len(postable),
                    "incomplete": incomplete,
                    "head_sha": head_sha,
                },
            }
            session.commit()
        except Exception:  # noqa: BLE001 - without the id the check is just not updated later
            logger.exception("could not record check run for review %s", review.id)
            session.rollback()
    _audit_safely(
        session,
        job,
        "check_run_created",
        {
            "check_run_id": resp.get("id"),
            "conclusion": check.conclusion,
            "title": check.title,
            "commit_sha": head_sha,
        },
    )
    return resp


def update_check_run_with_proofs(
    session: Session,
    github: object,
    *,
    review: Review,
    repo_full_name: str,
    proven: int,
    tried: int,
) -> bool:
    """Edit the review's published check run once the proof job is done.

    Title "Ido: N issues, M proven" and the proof line on top of the summary.
    Only `output` is sent: GitHub keeps the status and conclusion, so the
    check is never re-run and a failure never turns into a success. False
    (and nothing sent) when no check run was published for this review, or
    the edit already happened. Never raises: a GitHub problem is audited and
    the check stays as first published.
    """
    rec = dict((review.models or {}).get("check_run") or {})
    if not rec.get("id") or rec.get("proven") is not None or not repo_full_name or tried <= 0:
        return False
    title = proven_title(int(rec.get("total") or 0), proven, incomplete=bool(rec.get("incomplete")))
    output = {
        "title": title,
        "summary": proven_summary(str(rec.get("summary") or ""), proven=proven, tried=tried),
    }
    action, payload = "check_run_updated", {"check_run_id": rec["id"], "title": title}
    ok = True
    try:
        if github is None:
            raise GitHubError(0, "no GitHub client for this repository")
        github.update_check_run(repo_full_name, int(rec["id"]), output=output)  # type: ignore[attr-defined]
        rec.update(proven=proven, title=title, summary=output["summary"])
        review.models = {**(review.models or {}), "check_run": rec}
    except Exception as exc:  # noqa: BLE001 - token, network, API: the check stays
        action, ok = "check_run_update_failed", False
        payload["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("check run %s not updated: %s", rec["id"], payload["error"])
    _audit_safely(session, None, action, payload, review=review)
    try:
        session.commit()
    except Exception:  # noqa: BLE001 - the edit is on GitHub; the record is best effort
        logger.exception("could not record the check run edit for review %s", review.id)
        session.rollback()
    return ok


def _audit_safely(
    session: Session,
    job: ReviewJob | None,
    action: str,
    payload: dict,
    *,
    review: Review | None = None,
) -> None:
    """Audit on the review (proof-time edit) or on the review job (publish)."""
    entity_id: int | uuid.UUID
    try:
        if review is not None:
            entity_type, entity_id, job_id = "review", review.id, review.review_job_id
        elif job is not None:
            entity_type, entity_id, job_id = "review_job", job.id, job.id
        else:
            return
        audit(
            session,
            actor=ACTOR,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            job_id=job_id,
            payload=payload,
        )
    except Exception:  # noqa: BLE001 - the audit row is best effort here
        logger.exception("could not audit %s", action)
