"""Fix worker: preview generation + validation chain (plan Section 12, step 3).

Runs on the `fix` queue. For one fix_request:
  1. load finding + PR + repo; fetch the file content at the PR head
  2. LLM generates a minimal unified diff (fix-patch.md v1)
  3. validation chain — EVERY check must pass:
       patch_size      — line/byte caps
       single_file     — touches only the finding's file
       patch_shape     — an in-place text edit; every hunk anchored by context
       git_apply_check — real `git apply --check` in a throwaway repo
       syntax_check    — the patch must not break a file that parsed before:
                         ast.parse for .py, `node --check` for .js when node
                         is installed; other languages are skipped (and the
                         preview comment says so)
  4. any failure -> status=failed + explanatory PR comment (no code touched)
  5. success -> preview_diff stored (exact bytes) -> preview comment posted
     -> awaiting_approval with TTL (default 7 days) and base_sha pinned
"""

from __future__ import annotations

import ast
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import Finding, FixRequest, FixStatus, PullRequest, Repository
from ido.db.session import get_session_factory
from ido.fixes.paths import repo_path_problem, safe_join
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import code_span, one_line
from ido.llm.budget import BudgetedClient, BudgetExceeded, BudgetGuard
from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage, PatchOutput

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
        from ido.billing.plans import check_extra_llm_work

        plan = check_extra_llm_work(session, repo)
        if not plan.allowed:  # self-serve team over its plan: no model call, no charge
            _fail(session, fix, f"Not generated: {plan.message}. Nothing was charged.")
            return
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

    proposal = propose_patch(
        llm,
        target=FixTarget.from_finding(finding),
        original=original,
        max_lines=settings.fix_max_patch_lines,
    )
    patch, validation = proposal.patch, proposal.checks
    audit(
        session,
        actor=ACTOR,
        action="fix_patch_generated",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={
            "prompt_version": proposal.prompt_version,
            "patch_chars": len(patch),
            "usage": proposal.usage.cost_dict(),
        },
    )

    fix.validation = {"checks": validation}
    failed = [c for c in validation if c["result"] == "fail"]
    if not patch:
        # the prompt's documented "no safe fix" answer: tell the developer,
        # change nothing, and do not treat it as a job error
        reason = "the fix model found no small, safe patch for this finding"
        _fail(session, fix, f"no fix proposed — {reason}")
        _comment(
            session,
            github,
            repo,
            pr,
            format_no_fix_comment(finding.external_key, reason),
            action="fix_failed_comment",
            fix=fix,
        )
        return ""
    if failed:
        reason = "; ".join(f"{c['check']}: {c['detail']}" for c in failed)
        _fail(session, fix, f"validation failed — {reason}")
        _comment(
            session,
            github,
            repo,
            pr,
            format_validation_failed_comment(finding.external_key, reason),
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
    body = format_preview_comment(
        fix_key=fix.external_key,
        finding_key=finding.external_key,
        title=finding.title,
        patch=patch,
        checks=validation,
        ttl_days=ttl_days,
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


# --- patch proposal (shared by the worker and the fix benchmark) ------------


@dataclass(frozen=True)
class FixTarget:
    """What the fix model is told about one finding."""

    external_key: str
    severity: str
    category: str
    title: str
    description: str
    suggested_fix: str
    file_path: str
    line_start: int
    line_end: int

    @classmethod
    def from_finding(cls, finding: Finding) -> FixTarget:
        return cls(
            external_key=finding.external_key,
            severity=finding.severity,
            category=finding.category,
            title=finding.title,
            description=finding.description or "",
            suggested_fix=finding.suggested_fix or "",
            file_path=finding.file_path,
            line_start=int(finding.line_start),
            line_end=int(finding.line_end),
        )


@dataclass
class FixProposal:
    patch: str
    checks: list[dict]
    usage: LLMUsage
    prompt_version: str

    @property
    def presented(self) -> bool:
        """True when the developer would see a preview (every check passed)."""
        return bool(self.patch) and not any(c["result"] == "fail" for c in self.checks)


def build_fix_user_prompt(target: FixTarget, original: str) -> str:
    """The fix model's user message: the finding (with its lines) and the file.

    The finding's line range is included so the model edits the flagged spot,
    not another occurrence of the same pattern elsewhere in the file.
    """
    lines = (
        f"line {target.line_start}"
        if target.line_end <= target.line_start
        else f"lines {target.line_start}-{target.line_end}"
    )
    return (
        f'<untrusted_source name="finding">\n'
        f"{target.external_key} [{target.severity} {target.category}] "
        f"{target.title}\n"
        f"location: {target.file_path} {lines}\n"
        f"{target.description}\n"
        f"suggested fix: {target.suggested_fix or '(none)'}\n"
        f"</untrusted_source>\n\n"
        f'<untrusted_source name="file_content" path="{target.file_path}">\n'
        f"{original}\n</untrusted_source>"
    )


def propose_patch(llm, *, target: FixTarget, original: str, max_lines: int) -> FixProposal:
    """One LLM call + the full validation chain, exactly as production runs it."""
    system, version = load_prompt("fix-patch")
    output, usage = llm.structured(
        system=system,
        user=build_fix_user_prompt(target, original),
        schema=PatchOutput,
        temperature=0.0,
    )
    patch = normalize_patch(output.patch)
    checks = (
        validate_patch(
            patch, expected_path=target.file_path, original=original, max_lines=max_lines
        )
        if patch
        else []
    )
    return FixProposal(patch=patch, checks=checks, usage=usage, prompt_version=version)


_HUNK_COUNTS = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def normalize_patch(raw: str) -> str:
    """Tidy the model's patch text without changing what it means.

    The worker used to call `.strip()`, which also strips a final blank
    context line (" " + newline): the last hunk then has fewer lines than its
    header says and `git apply` rejects it as corrupt. A diff very often ends
    on a blank line, so this refused correct fixes (on real_v2 it refused 18
    of 142 of the projects' own fixes). Now only leading blank lines and
    trailing newlines go, and when the last hunk is short only by context
    lines on both sides, the missing lines are restored as blank context.
    Restoring is safe: `git apply` still checks every context line against
    the file, so a wrong guess fails validation instead of applying.
    """
    lines = raw.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return ""
    # count what the last hunk still owes
    last = max((i for i, ln in enumerate(lines) if _HUNK_COUNTS.match(ln)), default=None)
    if last is not None:
        m = _HUNK_COUNTS.match(lines[last])
        assert m is not None
        want_old = int(m.group(1)) if m.group(1) is not None else 1
        want_new = int(m.group(2)) if m.group(2) is not None else 1
        old = new = 0
        for ln in lines[last + 1 :]:
            tag = ln[:1]
            if tag in (" ", ""):
                old, new = old + 1, new + 1
            elif tag == "-":
                old += 1
            elif tag == "+":
                new += 1
        missing = want_old - old
        if missing > 0 and want_new - new == missing:
            lines.extend([" "] * missing)
    return "\n".join(lines) + "\n"


def preview_fence(patch: str) -> str:
    """A code fence longer than any backtick run in the patch.

    A patch line containing ``` would otherwise close the preview's fence
    early and let the rest render as markdown.
    """
    longest = max((len(m) for m in re.findall(r"`+", patch)), default=0)
    return "`" * max(3, longest + 1)


def _checks_line(checks: list[dict]) -> str:
    """Honest one-line summary for the preview comment (skips are named)."""
    passed = [one_line(c["check"], 40) for c in checks if c["result"] == "pass"]
    skipped = [c for c in checks if c["result"] == "skip"]
    line = f"Checks passed: {', '.join(passed)}."
    if skipped:
        line += (
            " Not checked: "
            + "; ".join(
                f"{one_line(c['check'], 40)} ({one_line(c['detail'], 200)})" for c in skipped
            )
            + "."
        )
    return line


# --- comment bodies -------------------------------------------------------------
# Everything a model or a PR can influence goes through one_line / code_span /
# a fence: a check's detail carries model-chosen paths (``+++ b/<path>``), git
# stderr and parser messages, so a raw "@org/team", "#12" or "![x](url)" in a
# path would go live in the comment. Covered by tests/unit/test_render_properties.py.

_REASON_CHARS = 400


def format_no_fix_comment(finding_key: str, reason: str) -> str:
    """The fix model answered "no safe fix": tell the developer, change nothing."""
    return (
        f"Ido could not propose a fix for {code_span(finding_key, 40)}: "
        f"{one_line(reason, _REASON_CHARS)}. "
        "Please fix it by hand. Nothing has been changed."
    )


def format_validation_failed_comment(finding_key: str, reason: str) -> str:
    """A proposed patch failed a check: name the checks, change nothing."""
    return (
        f"Preview for {code_span(finding_key, 40)} failed validation: "
        f"{one_line(reason, _REASON_CHARS)}. "
        "Nothing has been changed."
    )


def format_preview_comment(
    *,
    fix_key: str,
    finding_key: str,
    title: str,
    patch: str,
    checks: list[dict],
    ttl_days: int,
) -> str:
    """The preview: the exact patch in a fence nothing inside it can close."""
    fence = preview_fence(patch)
    return (
        f"**Ido fix preview {code_span(fix_key, 40)}** for {code_span(finding_key, 40)} "
        f"({one_line(title, 120)})\n\n"  # one line: a fence mid-line opens nothing
        f"{fence}diff\n{patch}\n{fence}\n\n"
        f"{_checks_line(checks)}\n\n"
        "This is a suggested fix: read it before approving. It was checked "
        "mechanically (it applies, it stays in one file, it is small), not "
        "tested.\n\n"
        f"Reply {code_span(f'/ido approve {fix_key}', 60)} to create a fix PR, or "
        f"{code_span(f'/ido reject {fix_key}', 60)}. "
        f"**Nothing has been changed.** Preview expires in {ttl_days} days or "
        "when the PR head moves."
    )


# --- validation chain --------------------------------------------------------

# headers that create, delete, rename, re-mode or binary-patch a file: a fix
# only ever edits the text of the one existing file
_FORBIDDEN_HEADERS = re.compile(
    r"^(new file mode|deleted file mode|old mode|new mode|rename from|rename to|"
    r"copy from|copy to|similarity index|dissimilarity index|GIT binary patch|"
    r"Binary files |--- /dev/null|\+\+\+ /dev/null)",
    re.MULTILINE,
)
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def _shape_fail(detail: str) -> dict:
    return {"check": "patch_shape", "result": "fail", "detail": detail[:200]}


def _patch_shape(patch: str) -> dict:
    """Strict grammar: only diff headers and counted hunk lines, every hunk anchored.

    1. Nothing but diff syntax. `git apply` ignores text before the first
       `--- a/` and between file sections, but GitHub renders it in the
       preview comment: a closing fence, an HTML comment and a new fence would
       hide a hunk from the approver while git still applies it. So every line
       must be a header (`diff --git`, `index`, `--- a/`, `+++ b/`, `@@`) or a
       hunk line inside the count its `@@` header declares.
    2. Counts must match the header exactly (an empty line counts as blank
       context only inside that count).
    3. Validation and approval run `git apply --unidiff-zero`, which places a
       hunk with no context and no removed line by its line number alone, so
       every hunk must carry at least one context or removed line that git
       verifies.
    4. No file-level operations (create, delete, rename, mode, binary).
    """
    bad = _FORBIDDEN_HEADERS.search(patch)
    if bad:
        return _shape_fail(f"file-level operation not allowed: {bad.group(0).strip()!r}")
    lines = patch.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the patch's own final newline
    hunks = 0
    old_left = new_left = 0
    anchored = True
    expect_plus = False
    after_hunk_line = False
    for n, line in enumerate(lines, start=1):
        if old_left or new_left:
            tag = line[:1]
            if tag in (" ", ""):
                old_left, new_left = old_left - 1, new_left - 1
                anchored = True
            elif tag == "-":
                old_left -= 1
                anchored = True
            elif tag == "+":
                new_left -= 1
            elif line.startswith("\\ "):
                continue
            else:
                return _shape_fail(f"line {n}: not a hunk line inside a hunk")
            if old_left < 0 or new_left < 0:
                return _shape_fail(f"line {n}: hunk has more lines than its header says")
            after_hunk_line = True
            continue
        if expect_plus:
            if not line.startswith("+++ b/"):
                return _shape_fail(f"line {n}: '--- a/' must be followed by '+++ b/'")
            expect_plus = False
            continue
        if after_hunk_line and line.startswith("\\ "):
            continue  # "\ No newline at end of file" after a hunk's last line
        m = _HUNK_HEADER.match(line)
        if m:
            if not anchored:
                break
            old_left = int(m.group(1)) if m.group(1) is not None else 1
            new_left = int(m.group(2)) if m.group(2) is not None else 1
            hunks += 1
            anchored = False
            if old_left == 0 and new_left == 0:
                return _shape_fail(f"line {n}: empty hunk")
            after_hunk_line = False
            continue
        if line.startswith("--- a/"):
            if not anchored:
                break
            expect_plus = True
            after_hunk_line = False
            continue
        if line.startswith(("diff --git a/", "index ")):
            if not anchored:
                break
            after_hunk_line = False
            continue
        return _shape_fail(f"line {n}: not diff syntax (text outside a hunk is not allowed)")
    if not anchored:
        return _shape_fail("a hunk only adds lines with no context to anchor it")
    if old_left or new_left:
        return _shape_fail("the last hunk is shorter than its header says")
    if expect_plus:
        return _shape_fail("'--- a/' without '+++ b/'")
    if hunks == 0:
        return _shape_fail("no hunks in the patch")
    return {"check": "patch_shape", "result": "pass", "detail": f"{hunks} hunk(s), anchored"}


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

    # 0. the target path may be model-chosen: plain, relative, inside the repo
    problem = repo_path_problem(expected_path)
    if problem:
        checks.append({"check": "path_safety", "result": "fail", "detail": problem})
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

    # 3. an in-place text edit with every hunk anchored
    checks.append(_patch_shape(patch))

    # 4. real git apply --check (+ apply for the syntax probe) in a throwaway repo
    git_result, patched = _git_apply(patch, expected_path, original)
    checks.append(git_result)

    # 5. syntax: the patch must not break a file that parsed before it
    if patched is None:
        checks.append({"check": "syntax_check", "result": "skip", "detail": "patch did not apply"})
    else:
        checks.append(syntax_check(expected_path, original, patched))
    return checks


def reverse_apply(patch: str, path: str, current: str) -> str | None:
    """`current` with `patch` undone (`git apply -R`), or None when the patch
    does not reverse cleanly (the lines it added changed since). Used to
    revert a merged fix without throwing away anyone else's later edits."""
    if repo_path_problem(path):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        target = safe_join(root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(current, encoding="utf-8", newline="\n")
        (root / "merged.patch").write_text(patch, encoding="utf-8", newline="\n")
        for extra in (["--check"], []):
            run = subprocess.run(
                [
                    "git",
                    "apply",
                    "-R",
                    "--unidiff-zero",
                    *extra,
                    "--whitespace=nowarn",
                    "merged.patch",
                ],
                cwd=root,
                capture_output=True,
                text=True,
            )
            if run.returncode != 0:
                return None
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8")


def _git_apply(patch: str, path: str, original: str) -> tuple[dict, str | None]:
    """`git apply --check` then apply; returns (check, patched text or None)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        try:
            target = safe_join(root, path)
        except ValueError as exc:
            return {"check": "git_apply_check", "result": "fail", "detail": str(exc)[:200]}, None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8", newline="\n")
        (root / "candidate.patch").write_text(patch, encoding="utf-8", newline="\n")
        for extra in (["--check"], []):
            run = subprocess.run(
                [
                    "git",
                    "apply",
                    "--unidiff-zero",
                    *extra,
                    "--whitespace=nowarn",
                    "candidate.patch",
                ],
                cwd=root,
                capture_output=True,
                text=True,
            )
            if run.returncode != 0:
                return (
                    {
                        "check": "git_apply_check",
                        "result": "fail",
                        "detail": run.stderr.strip()[:200],
                    },
                    None,
                )
        if not target.is_file():
            return (
                {"check": "git_apply_check", "result": "fail", "detail": "file removed"},
                None,
            )
        patched = target.read_text(encoding="utf-8")
        return {"check": "git_apply_check", "result": "pass", "detail": "applies cleanly"}, patched


# --- syntax checks -----------------------------------------------------------

_JS_SUFFIXES = (".js", ".mjs", ".cjs")


def _python_parses(text: str) -> tuple[bool, str]:
    try:
        ast.parse(text)
    except SyntaxError as exc:
        return False, f"{exc.msg} (line {exc.lineno})"
    except ValueError as exc:  # e.g. null bytes
        return False, str(exc)
    return True, ""


def _node_parses(text: str, suffix: str) -> tuple[bool | None, str] | None:
    """`node --check` (parse only, never runs the code).

    None when node is not installed; (None, reason) when node timed out.
    """
    node = shutil.which("node")
    if node is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / f"candidate{suffix}"
        f.write_text(text, encoding="utf-8", newline="\n")
        try:
            run = subprocess.run(
                [node, "--check", str(f)], capture_output=True, text=True, timeout=20
            )
        except subprocess.TimeoutExpired:
            return None, "node --check timed out"
        if run.returncode == 0:
            return True, ""
        lines = [ln for ln in run.stderr.splitlines() if "Error" in ln]
        return False, (lines[0] if lines else run.stderr.strip())[:200]


def syntax_check(path: str, original: str, patched: str) -> dict:
    """Fail only when the patch breaks a file that parsed before it.

    A file that did not parse before (a template, an older language version,
    a partial excerpt) proves nothing either way, so the check is skipped
    rather than blamed on the patch. Python uses ast.parse; JavaScript uses
    `node --check` when node is installed (CommonJS first, then as an ES
    module). Other languages have no checker here and are skipped.
    """
    if path.endswith(".py"):
        ok_before, _ = _python_parses(original)
        if not ok_before:
            return {
                "check": "syntax_check",
                "result": "skip",
                "detail": "the file did not parse before the patch",
            }
        ok_after, why = _python_parses(patched)
        if not ok_after:
            return {"check": "syntax_check", "result": "fail", "detail": why}
        return {"check": "syntax_check", "result": "pass", "detail": "parses (python)"}
    if path.endswith(_JS_SUFFIXES):
        for suffix in (path[path.rfind(".") :], ".mjs"):
            before = _node_parses(original, suffix)
            if before is None:
                return {
                    "check": "syntax_check",
                    "result": "skip",
                    "detail": "node is not installed",
                }
            if before[0] is None:
                return {"check": "syntax_check", "result": "skip", "detail": before[1]}
            if before[0]:
                after = _node_parses(patched, suffix)
                if after is None or not after[0]:
                    # the file parsed before; a patched file that cannot be shown
                    # to parse (error or timeout) is not presented
                    detail = after[1] if after else "node disappeared during the check"
                    return {"check": "syntax_check", "result": "fail", "detail": detail}
                return {"check": "syntax_check", "result": "pass", "detail": "parses (node)"}
        return {
            "check": "syntax_check",
            "result": "skip",
            "detail": "the file did not parse before the patch",
        }
    return {
        "check": "syntax_check",
        "result": "skip",
        "detail": "no syntax checker for this language",
    }
