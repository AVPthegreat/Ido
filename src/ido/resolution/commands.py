"""`/ido` resolution commands on PR comments (BR-007 through the PR itself).

  /ido resolve F-XXXXX <reason>          the issue was real and has been fixed
  /ido dismiss F-XXXXX <reason>          not worth acting on (teaches learnings)
  /ido false-positive F-XXXXX <reason>   the finding is wrong (alias: /ido fp)
  /ido reopen F-XXXXX <reason>           undo any of the above

The reason is the rest of that line. A comment is untrusted input: we extract
a fixed-shape command and keep the reason as data only (stored, escaped in the
dashboard, sanitized when echoed back to GitHub).

Authorization: only users with write access to the repository (GitHub
`admin`/`maintain`/`write`). Unlike `/ido fix`, the PR author alone is not
enough: an author must not be able to silence a security finding on their
own PR. Bots are ignored, which also stops Ido reacting to its own replies.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import Finding, PullRequest, Repository, Review
from ido.db.models_human import ResolutionAction
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import sanitize_comment
from ido.resolution.service import ResolutionError, apply_resolution

logger = logging.getLogger("ido.resolution")

WRITE_PERMISSIONS = {"admin", "maintain", "write"}

_RESOLUTION_RE = re.compile(
    r"(?:^|\s)/ido[ \t]+(?P<name>resolve|dismiss|false-positive|fp|reopen)"
    r"(?:[ \t]+(?P<target>F-[A-Z0-9]{5}))?(?![A-Z0-9-])(?P<reason>[^\r\n]*)",
    re.IGNORECASE,
)

_ACTIONS = {
    "resolve": ResolutionAction.resolved,
    "dismiss": ResolutionAction.dismissed,
    "false-positive": ResolutionAction.false_positive,
    "fp": ResolutionAction.false_positive,
    "reopen": ResolutionAction.reopened,
}

_PAST = {
    ResolutionAction.resolved: "resolved",
    ResolutionAction.dismissed: "dismissed",
    ResolutionAction.false_positive: "marked a false positive",
    ResolutionAction.reopened: "reopened",
}


@dataclass
class ResolutionCommand:
    action: ResolutionAction
    name: str  # as typed, lowercased
    target: str  # F-XXXXX or "" when missing
    reason: str


def parse_resolution_command(body: str) -> ResolutionCommand | None:
    """First resolution command in the comment, or None."""
    if not body:
        return None
    m = _RESOLUTION_RE.search(body)
    if m is None:
        return None
    name = m.group("name").lower()
    return ResolutionCommand(
        action=_ACTIONS[name],
        name=name,
        target=(m.group("target") or "").upper(),
        reason=(m.group("reason") or "").strip(),
    )


def _can_write(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, commenter: str
) -> bool:
    try:
        return github.get_collaborator_permission(repo_full_name, commenter) in WRITE_PERMISSIONS
    except Exception:  # noqa: BLE001 - any failure means "not proven" (fail closed)
        return False


def _reply(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, pr: PullRequest, text: str
) -> None:
    try:
        github.post_issue_comment(repo_full_name, pr.number, sanitize_comment(text))
    except Exception:  # noqa: BLE001 - the decision is stored; a lost reply is not fatal
        logger.exception("could not post resolution reply on %s#%s", repo_full_name, pr.number)


def handle_resolution_command(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    *,
    command: ResolutionCommand,
    repository: Repository,
    pr: PullRequest,
    commenter: str,
) -> dict:
    """Apply one parsed command. Commits. Returns a status dict for the webhook."""
    actor = f"user:{commenter}"
    if not command.target:
        _reply(
            github,
            repository.full_name,
            pr,
            f"@{commenter} that command needs a finding key and a reason, "
            f"for example: ido {command.name} F-ABCDE validated upstream.",
        )
        session.commit()
        return {"status": "ignored", "reason": "missing finding key"}

    if not _can_write(github, repository.full_name, commenter):
        audit(
            session,
            actor=actor,
            action="resolution_unauthorized",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"command": command.name, "target": command.target, "via": "pr_comment"},
        )
        session.commit()
        _reply(
            github,
            repository.full_name,
            pr,
            f"Only people with write access to this repository can change a finding's "
            f"status (asked by {commenter}). Nothing was changed.",
        )
        return {"status": "refused", "reason": "unauthorized"}

    finding = session.scalar(
        select(Finding)
        .join(Review, Finding.review_id == Review.id)
        .where(Review.pull_request_id == pr.id, Finding.external_key == command.target)
    )
    if finding is None:
        _reply(
            github,
            repository.full_name,
            pr,
            f"@{commenter} there is no finding {command.target} on this pull request.",
        )
        session.commit()
        return {"status": "ignored", "reason": f"no finding {command.target} on this PR"}

    try:
        outcome = apply_resolution(
            session,
            finding=finding,
            action=command.action,
            reason=command.reason,
            actor=actor,
            via="pr_comment",
        )
    except ResolutionError as exc:
        session.rollback()
        _reply(github, repository.full_name, pr, f"@{commenter} {exc.message} Nothing changed.")
        return {"status": "refused", "reason": exc.code}
    session.commit()

    note = " Ido will not raise this again on this file." if outcome.learning_id is not None else ""
    _reply(
        github,
        repository.full_name,
        pr,
        f"Finding {finding.external_key} {_PAST[command.action]} by {commenter}. "
        f"Reason: {outcome.resolution.reason}.{note} "
        f"The decision is recorded in the audit trail.",
    )
    return {
        "status": "ok",
        "finding": finding.external_key,
        "resolution": command.action.value,
        "finding_status": outcome.status.value,
        "resolution_id": outcome.resolution.id,
    }
