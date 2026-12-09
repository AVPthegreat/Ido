"""GitHub check run per review (APPROVAL P0-5): "Ido: 2 issues (1 high)" in the PR checks.

Off by default (`IDO_CHECK_RUN_ENABLED`): the GitHub App needs the
"Checks: read and write" permission (docs/DEPLOY.md). The conclusion is
`success` on a clean review, `failure` when a finding is at or above
`IDO_CHECK_RUN_FAIL_ON` (default `critical`), else `neutral`. A review that
did not fully run concludes `IDO_CHECK_INCOMPLETE_CONCLUSION` (default `failure`). A failed
check-run call never fails the review: it is audited and the review stands.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import ReviewJob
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


def _audit_safely(session: Session, job: ReviewJob, action: str, payload: dict) -> None:
    try:
        audit(
            session,
            actor=ACTOR,
            action=action,
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload=payload,
        )
    except Exception:  # noqa: BLE001 - the audit row is best effort here
        logger.exception("could not audit %s for job %s", action, job.id)
