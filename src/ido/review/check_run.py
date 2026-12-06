"""GitHub check run per review (APPROVAL P0-5): "Ido: 2 issues (1 high)" in the PR checks.

Off by default (`IDO_CHECK_RUN_ENABLED`): the GitHub App needs the
"Checks: read and write" permission (docs/DEPLOY.md). The conclusion is
`success` on a clean review, `failure` when a finding is at or above
`IDO_CHECK_RUN_FAIL_ON` (default `critical`), else `neutral`. A failed
check-run call never fails the review: it is audited and the review stands.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import ReviewJob
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import sanitize_comment
from ido.review.poster import (
    CLEAN_LINE,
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
    postable: list[GatedFinding], *, fail_on: str = "critical", receipt: Receipt | None = None
) -> CheckRun:
    counts = severity_counts(postable)
    rank = _fail_rank(fail_on)
    if not postable:
        conclusion = "success"
    elif rank >= 0 and any(counts[s] for s in SEVERITY_ORDER[: rank + 1]):
        conclusion = "failure"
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
        lines = [CLEAN_LINE]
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
        title=check_title(counts),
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
    receipt: Receipt | None,
    enabled: bool,
    fail_on: str,
) -> dict | None:
    """Create the completed check run; None when off or when GitHub refused it.

    Never raises for a GitHub error (missing checks:write, PAT auth, outage):
    the review is already posted, the failure is audited.
    """
    if not enabled:
        return None
    check = build_check_run(postable, fail_on=fail_on, receipt=receipt)
    try:
        resp = github.create_check_run(
            repo_full_name,
            name=CHECK_NAME,
            head_sha=head_sha,
            conclusion=check.conclusion,
            output=check.output(),
            external_id=str(job.id),
        )
    except GitHubError as exc:
        logger.warning("check run not created for %s@%s: %s", repo_full_name, head_sha, exc)
        audit(
            session,
            actor=ACTOR,
            action="check_run_failed",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={"status": exc.status, "commit_sha": head_sha},
        )
        return None
    audit(
        session,
        actor=ACTOR,
        action="check_run_created",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "check_run_id": resp.get("id"),
            "conclusion": check.conclusion,
            "title": check.title,
            "commit_sha": head_sha,
        },
    )
    return resp
