"""Fix workflow service: `/ido` command handling (plan Section 12, steps 1–7).

The state machine:
  preview_pending -> preview_ready -> awaiting_approval -> applied
                                       |-> expired (TTL) / preview_pending (head moved)
  any pre-applied state -> rejected | failed

Guardrails (non-negotiable):
  - authorization: repository writers only (re-checked at approve time); PRs
    whose head is in a fork are refused: Ido never writes to the base repo for them
  - head-move invalidation: approve re-checks base_sha against the live head
  - Ido never pushes to the PR branch: the only ref it creates is
    ido/fix/* (prefix configurable), after explicit approval, from the
    exact validated preview bytes re-derived against base_sha
"""

from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.core.errors import IdoError
from ido.core.ids import short_id
from ido.db.models import (
    Finding,
    FixRequest,
    FixStatus,
    JobStatus,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.fixes.commands import IdoCommand
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.github.render_guard import guard_title
from ido.github.sanitize import sanitize_comment
from ido.queue.enqueue import enqueue_fix_request, enqueue_review_job

logger = logging.getLogger("ido.fixes")

ACTOR = "ido-api"
WRITER_PERMISSIONS = {"admin", "write"}


class FixCommandError(IdoError):
    code = "fix_command_error"


def _is_authorized(
    github: GitHubClient | FakeGitHubClient,
    repo_full_name: str,
    commenter: str,
    pr: PullRequest,
) -> bool:
    """Repository write or admin only. API errors deny (fail closed).

    Being the PR author is NOT enough: on a public repository anyone can open
    a PR from a fork, and a fix approval makes Ido create a commit and an
    ido/fix/* branch in the base repository, where `on: push` workflows would
    run that code with the repository's secrets.
    """
    _ = pr
    return _is_writer(github, repo_full_name, commenter)


FORK_REFUSAL = (
    "Ido does not create fix branches for pull requests from forks: the fix "
    "branch would live in this repository and run its workflows. Apply the "
    "suggestion by hand on the fork. Nothing was changed."
)


def _live_pull(github: GitHubClient | FakeGitHubClient, repo_full_name: str, number: int) -> dict:
    try:
        return github.get_pull(repo_full_name, number) or {}
    except Exception:  # noqa: BLE001 - unknown = treated as a fork below
        return {}


def _same_repo_head(pull: dict, repo_full_name: str) -> bool:
    """True only when the PR's head branch provably lives in this repository.

    A fork PR, a deleted fork (head.repo is null) or an unreadable PR is
    treated as "not the same repository" (fail closed).
    """
    head_repo = (pull.get("head") or {}).get("repo") or {}
    name = str(head_repo.get("full_name") or "")
    return bool(name) and name.lower() == repo_full_name.lower()


def _queued_forced_job(session: Session, pull_request_id: int) -> ReviewJob | None:
    """A forced review of this PR enqueued within the debounce window that is
    really waiting in the queue."""
    from datetime import datetime, timedelta

    from sqlalchemy import func

    from ido.core.config import get_settings
    from ido.review.incremental import queued_in_redis

    db_now = session.scalar(select(func.now()))
    if not isinstance(db_now, datetime):
        return None
    window = timedelta(minutes=max(get_settings().review_debounce_minutes, 1))
    for job in session.scalars(
        select(ReviewJob)
        .where(
            ReviewJob.pull_request_id == pull_request_id,
            ReviewJob.trigger == "manual",
            ReviewJob.status == JobStatus.queued.value,
            ReviewJob.enqueued_at >= db_now - window,
        )
        .order_by(ReviewJob.enqueued_at.desc())
        .limit(3)
    ):
        if queued_in_redis(job.id):
            return job
    return None


def _is_writer(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, commenter: str
) -> bool:
    """Repository write or admin. API errors deny (fail closed)."""
    try:
        return github.get_collaborator_permission(repo_full_name, commenter) in WRITER_PERMISSIONS
    except Exception:  # noqa: BLE001 - any failure means "not proven"
        return False


def _finding_for(session: Session, pr: PullRequest, key: str) -> Finding | None:
    return session.scalar(
        select(Finding)
        .join(Review, Finding.review_id == Review.id)
        .where(
            Review.pull_request_id == pr.id,
            Finding.external_key == key,
            Finding.gate_status == "passed",
        )
    )


def _post_and_audit(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    repo_full_name: str,
    pr: PullRequest,
    body: str,
    *,
    action: str,
    fix: FixRequest | None = None,
) -> None:
    resp = github.post_issue_comment(repo_full_name, pr.number, body)
    audit(
        session,
        actor=ACTOR,
        action=action,
        entity_type="pull_request",
        entity_id=pr.id,
        payload={
            "comment_id": resp.get("id"),
            "fix_key": fix.external_key if fix else None,
        },
    )


def _fix_on_this_pr(
    session: Session, pr: PullRequest, repository: Repository, key: str
) -> FixRequest | None:
    """The fix with this key only if its finding was reviewed on THIS PR.

    The PR row is unique per (repository, number) and the repository belongs to
    one installation, so this scopes the key to installation, repo and PR.
    """
    if pr.repository_id != repository.id:
        return None
    return session.scalar(
        select(FixRequest)
        .join(Finding, FixRequest.finding_id == Finding.id)
        .join(Review, Finding.review_id == Review.id)
        .where(FixRequest.external_key == key, Review.pull_request_id == pr.id)
    )


def _active_fix_for_finding(session: Session, finding_id: int) -> FixRequest | None:
    active = {
        FixStatus.preview_pending.value,
        FixStatus.preview_ready.value,
        FixStatus.awaiting_approval.value,
    }
    return session.scalar(
        select(FixRequest).where(FixRequest.finding_id == finding_id, FixRequest.status.in_(active))
    )


def handle_fix_command(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    *,
    command: IdoCommand,
    repository: Repository,
    pr: PullRequest,
    commenter: str,
    commenter_id: int | None = None,
) -> dict:
    """Dispatch one parsed /ido command. Returns a status dict for the API.
    `commenter_id` is the GitHub account id from the webhook (teaching mode
    matches instructors by id, ido.teaching.gating)."""
    if command.name == "review":
        # Only a repository writer can force a full review past the per-PR
        # re-review limits. Anyone else, the PR author included (on a public
        # repo the author may be any outsider with a fork), gets a normal
        # (incremental, limited, debounced) review.
        forced = _is_writer(github, repository.full_name, commenter)
        if forced:
            # collapse: one queued forced review per PR is enough, but only into
            # a recent job confirmed in the queue (a row saved while Redis was
            # down never runs and must not swallow later commands)
            queued = _queued_forced_job(session, pr.id)
            if queued is not None:
                session.commit()
                return {"status": "enqueued", "job_id": str(queued.id), "collapsed": True}
        job = ReviewJob(
            pull_request_id=pr.id,
            trigger="manual" if forced else "comment",
            commit_sha=pr.head_sha,
        )
        session.add(job)
        session.flush()
        audit(
            session,
            actor=f"user:{commenter}",
            action="rerequest_review",
            entity_type="pull_request",
            entity_id=pr.id,
            job_id=job.id,
            payload={"forced": forced},
        )
        session.commit()
        try:
            enqueue_review_job(str(job.id))
        except Exception:
            # not queued: never leave a "queued" row that will not run
            job.status = JobStatus.failed.value
            job.error = "could not enqueue (queue unavailable)"
            session.commit()
            raise
        session.commit()
        return {"status": "enqueued", "job_id": str(job.id)}

    if command.name == "fix":
        return _handle_fix_request(
            session,
            github,
            command=command,
            repository=repository,
            pr=pr,
            commenter=commenter,
            commenter_id=commenter_id,
        )
    if command.name in ("approve", "reject"):
        return _handle_fix_decision(
            session, github, command=command, repository=repository, pr=pr, commenter=commenter
        )
    return {"status": "ignored"}


def _handle_fix_request(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    *,
    command: IdoCommand,
    repository: Repository,
    pr: PullRequest,
    commenter: str,
    commenter_id: int | None = None,
) -> dict:
    repo_full_name = repository.full_name
    if not command.target or command.target_kind != "F":
        return {"status": "ignored", "reason": "/ido fix needs a finding key (F-XXXXX)"}

    if not _is_authorized(github, repo_full_name, commenter, pr):
        audit(
            session,
            actor=f"user:{commenter}",
            action="fix_unauthorized",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"command": command.name, "target": command.target},
        )
        session.commit()
        _post_and_audit(
            session,
            github,
            repo_full_name,
            pr,
            sanitize_comment(
                f"Fix requests are limited to people with write access to this "
                f"repository (asked by {commenter}). Nothing was changed."
            ),
            action="fix_unauthorized_comment",
        )
        session.commit()
        return {"status": "refused", "reason": "unauthorized"}

    if not _same_repo_head(_live_pull(github, repo_full_name, pr.number), repo_full_name):
        audit(
            session,
            actor=f"user:{commenter}",
            action="fix_refused_fork",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"command": command.name, "target": command.target},
        )
        session.commit()
        _post_and_audit(
            session, github, repo_full_name, pr, FORK_REFUSAL, action="fix_fork_comment"
        )
        session.commit()
        return {"status": "refused", "reason": "fork"}

    finding = _finding_for(session, pr, command.target)
    if finding is None:
        return {"status": "ignored", "reason": f"no passed finding {command.target} on this PR"}

    # teaching mode: a hint first; the full fix is the instructor's call (ido.teaching.gating)
    from ido.teaching.gating import decide_fix, instructor_ids, teaching_for

    teaching = teaching_for(session, github, repository)
    decision = decide_fix(
        teaching,
        commenter_id=commenter_id,
        instructors=instructor_ids(repository, teaching) if teaching is not None else set(),
        finding_created_at=finding.created_at,
    )
    if teaching is not None:
        audit(
            session,
            actor=f"user:{commenter}",
            action="fix_teaching_allowed" if decision.allowed else "fix_teaching_locked",
            entity_type="finding",
            entity_id=finding.external_key,
            payload={"reason": decision.reason, "source": teaching.source},
        )
        session.commit()
    if not decision.allowed:
        _post_and_audit(
            session,
            github,
            repo_full_name,
            pr,
            sanitize_comment(decision.message),
            action="fix_teaching_locked_comment",
        )
        session.commit()
        return {"status": "refused", "reason": "teaching"}

    existing = _active_fix_for_finding(session, finding.id)
    if existing is not None:
        return {
            "status": "duplicate",
            "fix_id": str(existing.id),
            "fix_key": existing.external_key,
        }

    fix = FixRequest(
        external_key=short_id("FX"),
        finding_id=finding.id,
        requested_by_login=commenter,
        status=FixStatus.preview_pending.value,
    )
    session.add(fix)
    session.flush()
    audit(
        session,
        actor=f"user:{commenter}",
        action="fix_requested",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"finding": finding.external_key, "fix_key": fix.external_key},
    )
    session.commit()
    enqueue_fix_request(str(fix.id))
    audit(
        session,
        actor=ACTOR,
        action="fix_enqueued",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"queue": "fix"},
    )
    session.commit()
    return {"status": "enqueued", "fix_id": str(fix.id), "fix_key": fix.external_key}


def _handle_fix_decision(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    *,
    command: IdoCommand,
    repository: Repository,
    pr: PullRequest,
    commenter: str,
) -> dict:
    repo_full_name = repository.full_name
    if not command.target or command.target_kind != "FX":
        return {"status": "ignored", "reason": f"/ido {command.name} needs a fix key (FX-XXXXX)"}

    fix = _fix_on_this_pr(session, pr, repository, command.target)
    if fix is None:
        # FX keys are public in PR comments: a key from another PR, repository or
        # installation must not be approvable or rejectable from here
        return {"status": "ignored", "reason": f"no such fix {command.target} on this PR"}

    if command.name == "reject":
        if not _is_authorized(github, repo_full_name, commenter, pr):
            return {"status": "refused", "reason": "unauthorized"}
        if fix.status in (FixStatus.applied.value, FixStatus.rejected.value):
            return {"status": "ignored", "reason": f"fix already {fix.status}"}
        fix.status = FixStatus.rejected.value
        audit(
            session,
            actor=f"user:{commenter}",
            action="fix_rejected",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={},
        )
        session.commit()
        return {"status": "rejected", "fix_key": fix.external_key}

    # --- approve --------------------------------------------------------------
    if fix.status != FixStatus.awaiting_approval.value:
        return {"status": "ignored", "reason": f"fix is {fix.status}, not awaiting approval"}

    if not _is_authorized(github, repo_full_name, commenter, pr):
        audit(
            session,
            actor=f"user:{commenter}",
            action="fix_unauthorized",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={"command": "approve"},
        )
        session.commit()
        return {"status": "refused", "reason": "unauthorized"}

    expires_at = fix.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)  # sqlite returns naive
    if expires_at is not None and datetime.now(UTC) > expires_at:
        fix.status = FixStatus.expired.value
        audit(
            session,
            actor=ACTOR,
            action="fix_expired",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={"at": "approve"},
        )
        session.commit()
        _post_and_audit(
            session,
            github,
            repo_full_name,
            pr,
            f"Preview {fix.external_key} expired — request it again with `/ido fix`.",
            action="fix_expired_comment",
            fix=fix,
        )
        session.commit()
        return {"status": "expired", "fix_key": fix.external_key}

    try:
        pull = github.get_pull(repo_full_name, pr.number) or {}
    except Exception as exc:  # noqa: BLE001 - classified below
        if _transient(exc):
            return _retry_later(session, fix, exc)
        pull = {}  # unreadable PR: treated as a fork (fail closed)
    if not _same_repo_head(pull, repo_full_name):
        fix.status = FixStatus.failed.value
        fix.error = "refused: the PR head is in a fork"
        audit(
            session,
            actor=ACTOR,
            action="fix_refused_fork",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={"approved_by": f"user:{commenter}"},
        )
        session.commit()
        _post_and_audit(
            session, github, repo_full_name, pr, FORK_REFUSAL, action="fix_fork_comment", fix=fix
        )
        session.commit()
        return {"status": "refused", "reason": "fork"}

    # head-move invalidation: the preview was validated against base_sha
    head_now = (pull.get("head") or {}).get("sha", "")
    if head_now and head_now != fix.base_sha:
        fix.status = FixStatus.preview_pending.value
        audit(
            session,
            actor=ACTOR,
            action="fix_invalidated_head_moved",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={"was": fix.base_sha, "now": head_now},
        )
        session.commit()
        enqueue_fix_request(str(fix.id))
        session.commit()
        _post_and_audit(
            session,
            github,
            repo_full_name,
            pr,
            f"Preview {fix.external_key} is stale (the PR head moved). "
            "Regenerating against the new head — nothing has been changed.",
            action="fix_invalidated_comment",
            fix=fix,
        )
        session.commit()
        return {"status": "regenerating", "fix_key": fix.external_key}

    # apply: derive the new file content from the validated preview bytes,
    # push an ido/fix/* branch, open a PR stacked on the feature branch
    finding = session.get(Finding, fix.finding_id)
    if finding is None:
        fix.status = FixStatus.failed.value
        fix.error = "finding row missing"
        session.commit()
        return {"status": "failed", "reason": fix.error}
    settings = get_settings()
    branch = f"{settings.fix_branch_prefix}{finding.external_key}-{fix.base_sha[:7]}"
    try:
        original = github.get_file_contents(repo_full_name, finding.file_path, ref=fix.base_sha)
        new_content = apply_preview(original, fix.preview_diff)
    except Exception as exc:  # noqa: BLE001 - preview no longer applicable
        if _transient(exc):
            return _retry_later(session, fix, exc)
        fix.status = FixStatus.failed.value
        fix.error = f"preview no longer applies: {exc}"[:500]
        session.commit()
        audit(
            session,
            actor=ACTOR,
            action="fix_apply_failed",
            entity_type="fix_request",
            entity_id=fix.id,
            payload={"error": fix.error},
        )
        session.commit()
        return {"status": "failed", "reason": fix.error}

    from ido.fixes.push import delete_fix_branch, push_patch_branch

    # the fix PR is stacked on the PR's own (same-repository) head branch; never
    # fall back to a default branch such as main
    fix_base = str((pull.get("head") or {}).get("ref") or pr.head_ref or "")
    if not fix_base:
        return _fail_apply(session, fix, "fix not pushed: the PR head branch is unknown")

    try:
        commit_sha, branch = push_patch_branch(
            github,
            repo_full_name=repo_full_name,
            head_sha=fix.base_sha,
            branch=branch,
            path=finding.file_path,
            new_content=new_content,
            message=(
                # model-written title: no live "Fixes #12" / "owner/repo#3"; the
                # requester as plain text (an @ in a commit message pings them)
                f"Ido fix for {finding.external_key}: "
                f"{guard_title(finding.title, where='commit_message')}\n\n"
                f"Requested by {fix.requested_by_login} (preview {fix.external_key})."
            ),
            fallback_suffix=fix.external_key,
        )
    except (IdoError, GitHubError) as exc:  # no branch was created
        if _transient(exc):
            return _retry_later(session, fix, exc)
        return _fail_apply(session, fix, f"fix not pushed: {exc}")
    try:
        fix_pr = github.create_pull(
            repo_full_name,
            title=f"Ido fix: {finding.title} ({finding.external_key})",
            head=branch,
            base=fix_base,
            body=(
                f"Fix for finding {finding.external_key} from preview {fix.external_key} "
                f"(approved by `@{commenter}`).\n\nStacked on the feature branch — the "
                "author merges or closes this. Nothing was pushed to their branch."
            ),
        )
    except GitHubError as exc:
        # do not leave an orphan ido/fix/* branch behind (only ours is deleted)
        cleaned = delete_fix_branch(github, repo_full_name, branch, settings.fix_branch_prefix)
        if cleaned and _transient(exc):
            return _retry_later(session, fix, exc)
        return _fail_apply(
            session,
            fix,
            f"fix PR not opened: {exc}"
            + ("" if cleaned else f" (branch {branch} could not be removed)"),
        )
    fix.status = FixStatus.applied.value
    fix.branch = branch
    fix.fix_pr_number = fix_pr["number"]
    audit(
        session,
        actor=ACTOR,
        action="fix_applied",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={
            "branch": branch,
            "commit_sha": commit_sha,
            "fix_pr_number": fix_pr["number"],
            "approved_by": f"user:{commenter}",
        },
    )
    session.commit()
    return {
        "status": "applied",
        "fix_key": fix.external_key,
        "branch": branch,
        "fix_pr_number": fix_pr["number"],
    }


def _transient(exc: BaseException) -> bool:
    """A GitHub hiccup worth retrying: 5xx, 429 or a network/timeout error."""
    import httpx

    if isinstance(exc, GitHubError):
        return exc.status >= 500 or exc.status == 429
    return isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError))


def _retry_later(session: Session, fix: FixRequest, exc: BaseException) -> dict:
    """Keep the preview awaiting approval: nothing was changed, approve again."""
    audit(
        session,
        actor=ACTOR,
        action="fix_approve_retryable",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"error": str(exc)[:300]},
    )
    session.commit()
    return {
        "status": "retry",
        "fix_key": fix.external_key,
        "reason": "GitHub API error; nothing was changed, approve again",
    }


def _fail_apply(session: Session, fix: FixRequest, error: str) -> dict:
    fix.status = FixStatus.failed.value
    fix.error = error[:500]
    audit(
        session,
        actor=ACTOR,
        action="fix_apply_failed",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"error": fix.error},
    )
    session.commit()
    return {"status": "failed", "reason": fix.error}


def apply_preview(original: str, patch: str) -> str:
    """Deterministically apply the validated preview to the original content.

    Runs the patch through real `git apply` in a throwaway repo — the same
    mechanism validation used — so the pushed bytes are exactly the previewed
    bytes. Raises when the patch no longer applies.
    """
    m = re.search(r"^\+\+\+ b/(\S+)", patch, re.MULTILINE)
    if m is None:
        raise IdoError("preview patch has no target path")
    rel_path = m.group(1)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8", newline="\n")
        (root / "preview.patch").write_text(patch, encoding="utf-8", newline="\n")
        run = subprocess.run(
            ["git", "apply", "--unidiff-zero", "--whitespace=nowarn", "preview.patch"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if run.returncode != 0:
            raise IdoError(f"patch does not apply: {run.stderr.strip()[:200]}")
        return target.read_text(encoding="utf-8")
