"""Fix worker: preview generation + validation chain (plan Section 12, step 3).

Runs on the `fix` queue. For one fix_request:
  1. load finding + PR + repo; fetch the file content at the PR head
  2. LLM generates a minimal unified diff (fix-patch.md v1)
  3. validation chain — EVERY check must pass:
       patch_size      — line/byte caps
       single_file     — touches only the finding's file
       git_apply_check — real `git apply --check` in a throwaway repo
       syntax_check    — ast.parse for .py (skipped for other languages)
  4. any failure -> status=failed + explanatory PR comment (no code touched)
  5. success -> preview_diff stored (exact bytes) -> preview comment posted
     -> awaiting_approval with TTL (default 7 days) and base_sha pinned
"""

from __future__ import annotations

import ast
import logging
import re
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import Finding, FixRequest, FixStatus, PullRequest, Repository
from ido.db.session import get_session_factory
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import sanitize_comment
from ido.llm.budget import BudgetedClient, BudgetExceeded, BudgetGuard
from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import PatchOutput

logger = logging.getLogger("ido.fixes.worker")

ACTOR = "ido-worker"


def build_fix_github_client(session: Session, repository: Repository):
    """Same auth rule as review jobs: PAT for dev, installation token otherwise."""
    from ido.review.jobs import build_github_client

    return build_github_client(session, repository)


def build_fix_llm() -> LLMClient:
    """The fix generator's model (TR-005 role "fix")."""
    from ido.llm.router import build_router

    return build_router().for_role("fix")


def run_fix_request(fix_id: str) -> None:
    session = get_session_factory()()
    guard: BudgetGuard | None = None
    try:
        fix = session.get(FixRequest, int(fix_id))
        if fix is None:
            raise RuntimeError(f"fix request {fix_id} not found")
        if fix.status != FixStatus.preview_pending.value:
            logger.info("fix %s is %s — idempotent skip", fix.external_key, fix.status)
            return

        finding = session.get(Finding, fix.finding_id)
        if finding is None:
            raise RuntimeError(f"finding {fix.finding_id} missing for fix {fix.external_key}")
        from ido.db.models import Review

        review = session.get(Review, finding.review_id)
        if review is None:
            raise RuntimeError(f"review missing for fix {fix.external_key}")
        pr = session.get(PullRequest, review.pull_request_id)
        repo = session.get(Repository, pr.repository_id if pr else None)
        if pr is None or repo is None:
            raise RuntimeError(f"PR/repo rows missing for fix {fix.external_key}")
        github = build_fix_github_client(session, repo)
        guard = BudgetGuard.for_job(
            session, fix_request_id=fix.external_key, installation_id=repo.installation_id
        )
        llm = BudgetedClient(build_fix_llm(), guard, "fix")

        result = _generate_preview(
            session,
            github=github,
            llm=llm,
            fix=fix,
            finding=finding,
            pr=pr,
            repo=repo,
        )
        guard.flush(session)
        session.commit()
        _ = result
    except BudgetExceeded as exc:
        # a spent budget will not recover on retry: fail the preview, don't raise
        session.rollback()
        fix = session.get(FixRequest, int(fix_id))
        if fix is not None and fix.status == FixStatus.preview_pending.value:
            _fail(session, fix, f"LLM budget reached ({exc.cap}); no patch generated")
    except Exception as exc:
        session.rollback()
        if guard is not None:
            guard.flush(session)
            session.commit()
        fix = session.get(FixRequest, int(fix_id))
        if fix is not None and fix.status == FixStatus.preview_pending.value:
            _fail(session, fix, f"{type(exc).__name__}: {exc}"[:500])
        raise
    finally:
        session.close()


def _generate_preview(
    session: Session,
    *,
    github: GitHubClient | FakeGitHubClient,
    llm,
    fix: FixRequest,
    finding: Finding,
    pr: PullRequest,
    repo: Repository,
) -> str:
    settings = get_settings()
    head_sha = pr.head_sha
    fix.base_sha = head_sha

    original = github.get_file_contents(repo.full_name, finding.file_path, ref=head_sha)

    system, version = load_prompt("fix-patch")
    user = (
        f'<untrusted_source name="finding">\n'
        f"{finding.external_key} [{finding.severity} {finding.category}] "
        f"{finding.title}\n{finding.description}\n"
        f"suggested fix: {finding.suggested_fix or '(none)'}\n"
        f"</untrusted_source>\n\n"
        f'<untrusted_source name="file_content" path="{finding.file_path}">\n'
        f"{original}\n</untrusted_source>"
    )
    output, usage = llm.structured(system=system, user=user, schema=PatchOutput, temperature=0.0)
    patch = output.patch.strip()
    if patch and not patch.endswith("\n"):
        patch += "\n"  # git apply requires a newline-terminated patch
    audit(
        session,
        actor=ACTOR,
        action="fix_patch_generated",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"prompt_version": version, "patch_chars": len(patch), "usage": usage.cost_dict()},
    )

    validation = validate_patch(
        patch,
        expected_path=finding.file_path,
        original=original,
        max_lines=settings.fix_max_patch_lines,
    )
    fix.validation = {"checks": validation}
    failed = [c for c in validation if c["result"] == "fail"]
    if failed or not patch:
        reason = "; ".join(f"{c['check']}: {c['detail']}" for c in failed) or (
            "model returned an empty patch (no safe fix)"
        )
        _fail(session, fix, f"validation failed — {reason}")
        _comment(
            session,
            github,
            repo,
            pr,
            f"Preview for {finding.external_key} failed validation: {reason}. "
            "Nothing has been changed.",
            action="fix_failed_comment",
            fix=fix,
        )
        raise RuntimeError(f"fix {fix.external_key} validation failed: {reason}")

    fix.preview_diff = patch
    fix.status = FixStatus.preview_ready.value
    session.commit()

    # preview comment -> awaiting_approval with TTL
    ttl_days = settings.fix_preview_days
    fix.status = FixStatus.awaiting_approval.value
    fix.expires_at = datetime.now(UTC) + timedelta(days=ttl_days)
    body = (
        f"**Ido fix preview {fix.external_key}** for `{finding.external_key}` "
        f"({sanitize_comment(finding.title, max_chars=120)})\n\n"
        f"```diff\n{patch}\n```\n\n"
        f"Validation: all {len(validation)} checks passed "
        f"({', '.join(c['check'] for c in validation)}).\n\n"
        f"Reply `/ido approve {fix.external_key}` to create a fix PR, or "
        f"`/ido reject {fix.external_key}`. "
        f"**Nothing has been changed.** Preview expires in {ttl_days} days or "
        "when the PR head moves."
    )
    resp = github.post_issue_comment(repo.full_name, pr.number, body)
    fix.comment_id = resp.get("id")
    audit(
        session,
        actor=ACTOR,
        action="fix_preview_ready",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={
            "base_sha": head_sha,
            "expires_at": fix.expires_at.isoformat(),
            "comment_id": resp.get("id"),
        },
    )
    session.commit()
    return patch


def _fail(session: Session, fix: FixRequest, error: str) -> None:
    fix.status = FixStatus.failed.value
    fix.error = error
    audit(
        session,
        actor=ACTOR,
        action="fix_failed",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"error": error},
    )
    session.commit()


def _comment(
    session: Session,
    github: GitHubClient | FakeGitHubClient,
    repo: Repository,
    pr: PullRequest,
    body: str,
    *,
    action: str,
    fix: FixRequest,
) -> None:
    resp = github.post_issue_comment(repo.full_name, pr.number, body)
    audit(
        session,
        actor=ACTOR,
        action=action,
        entity_type="fix_request",
        entity_id=fix.id,
        payload={"comment_id": resp.get("id")},
    )


# --- validation chain --------------------------------------------------------


def validate_patch(
    patch: str,
    *,
    expected_path: str,
    original: str,
    max_lines: int,
) -> list[dict]:
    """Every check returns {check, result: pass|fail|skip, detail}."""
    checks: list[dict] = []

    if not patch:
        checks.append({"check": "patch_size", "result": "fail", "detail": "empty patch"})
        return checks

    # 1. size caps
    lines = patch.count("\n") + 1
    if lines > max_lines:
        checks.append(
            {"check": "patch_size", "result": "fail", "detail": f"{lines} lines > cap {max_lines}"}
        )
    else:
        checks.append({"check": "patch_size", "result": "pass", "detail": f"{lines} lines"})

    # 2. touches only the finding's file
    old_paths = re.findall(r"^--- a/(\S+)", patch, re.MULTILINE)
    new_paths = re.findall(r"^\+\+\+ b/(\S+)", patch, re.MULTILINE)
    paths = set(old_paths + new_paths)
    if paths != {expected_path}:
        checks.append(
            {
                "check": "single_file",
                "result": "fail",
                "detail": f"paths {sorted(paths)} != [{expected_path!r}]",
            }
        )
    else:
        checks.append({"check": "single_file", "result": "pass", "detail": expected_path})

    # 3. real git apply --check (+ apply for the syntax probe) in a throwaway repo
    git_result = _git_apply_check(patch, expected_path, original)
    checks.append(git_result)
    applied = git_result["result"] == "pass"

    # 4. syntax check for python (skip other languages: no toolchain assumed)
    if applied and expected_path.endswith(".py"):
        syntax = _syntax_check(patch, expected_path, original)
        checks.append(syntax)
    else:
        checks.append(
            {
                "check": "syntax_check",
                "result": "skip",
                "detail": "not a python file or patch did not apply",
            }
        )
    return checks


def _git_apply_check(patch: str, path: str, original: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8", newline="\n")
        (root / "candidate.patch").write_text(patch, encoding="utf-8", newline="\n")
        check = subprocess.run(
            ["git", "apply", "--unidiff-zero", "--check", "--whitespace=nowarn", "candidate.patch"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if check.returncode != 0:
            return {
                "check": "git_apply_check",
                "result": "fail",
                "detail": check.stderr.strip()[:200],
            }
        apply = subprocess.run(
            ["git", "apply", "--unidiff-zero", "--whitespace=nowarn", "candidate.patch"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if apply.returncode != 0:
            return {
                "check": "git_apply_check",
                "result": "fail",
                "detail": apply.stderr.strip()[:200],
            }
        patched = target.read_text(encoding="utf-8")
        _ = patched
        return {"check": "git_apply_check", "result": "pass", "detail": "applies cleanly"}


def _syntax_check(patch: str, path: str, original: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8", newline="\n")
        (root / "candidate.patch").write_text(patch, encoding="utf-8", newline="\n")
        subprocess.run(
            ["git", "apply", "--unidiff-zero", "--whitespace=nowarn", "candidate.patch"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        try:
            ast.parse(target.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            return {
                "check": "syntax_check",
                "result": "fail",
                "detail": f"{exc.msg} (line {exc.lineno})",
            }
        return {"check": "syntax_check", "result": "pass", "detail": "parses"}
