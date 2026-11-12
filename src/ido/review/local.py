"""Local review loop: `ido review-local --repo . --base main --head feature`.

The same pipeline as GitHub-triggered reviews, fed from a local git diff:
the diff is shaped into GitHub PR-files format and pushed through a
FakeGitHubClient, so not one line of pipeline code differs. No posting,
no network, sqlite audit trail under <repo>/.ido/.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from ido.db.base import Base
from ido.db.models import Installation, PullRequest, Repository, ReviewJob
from ido.github.fake import FakeGitHubClient


def _git(repo: str, *args: str) -> str:
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True)
    return result.stdout


def split_diff(diff_text: str) -> list[dict]:
    """Split `git diff` output into GitHub-files-shaped dicts."""
    sections = re.split(r"(?=^diff --git )", diff_text, flags=re.MULTILINE)
    files: list[dict] = []
    for sec in sections:
        sec = sec.strip("\n")
        if not sec.startswith("diff --git"):
            continue
        first = sec.splitlines()[0]
        m = re.match(r"diff --git a/(.+) b/(.+)$", first)
        if not m:
            continue
        path = m.group(2)
        if "\nnew file mode" in sec:
            status = "added"
        elif "\ndeleted file mode" in sec:
            status = "removed"
        elif "\nrename from" in sec:
            status = "renamed"
        else:
            status = "modified"
        files.append({"filename": path, "status": status, "patch": sec})
    return files


def collect_local_pr(repo: str, base: str, head: str) -> tuple[dict, list[dict], dict]:
    """Return (pull_data, files_data, extra_meta) in GitHub shapes."""
    head_sha = _git(repo, "rev-parse", head).strip()
    base_sha = _git(repo, "rev-parse", base).strip()
    title = _git(repo, "log", "-1", "--format=%s", head).strip()
    diff_text = _git(repo, "diff", "--no-color", f"{base}...{head}")

    pull_data = {
        "title": title or f"{head} -> {base}",
        "body": "",
        "state": "open",
        "head": {"sha": head_sha, "ref": head},
        "base": {"sha": base_sha, "ref": base},
    }
    files_data = split_diff(diff_text)
    meta = {"head_sha": head_sha, "base_sha": base_sha, "title": title}
    return pull_data, files_data, meta


def _local_rows(
    session: Session, *, repo_name: str, meta: dict, base: str, head: str
) -> tuple[Repository, PullRequest]:
    """Get-or-create the local installation/repo/PR rows (re-runs reuse them).

    The local DB holds exactly one pseudo-installation (id 0), one repo
    (github_repo_id 0) and one PR (#0); each run updates the PR's head.
    """
    installation = session.scalar(select(Installation).where(Installation.installation_id == 0))
    if installation is None:
        installation = Installation(installation_id=0, account_login="local", account_type="User")
        session.add(installation)
        session.flush()
    repository = session.scalar(select(Repository).where(Repository.github_repo_id == 0))
    if repository is None:
        repository = Repository(
            github_repo_id=0, installation_id=installation.id, full_name=repo_name
        )
        session.add(repository)
        session.flush()
    else:
        repository.full_name = repo_name
    pr = session.scalar(
        select(PullRequest).where(
            PullRequest.repository_id == repository.id, PullRequest.number == 0
        )
    )
    if pr is None:
        pr = PullRequest(repository_id=repository.id, number=0)
        session.add(pr)
    pr.head_sha = meta["head_sha"]
    pr.base_sha = meta["base_sha"]
    pr.head_ref = head
    pr.base_ref = base
    pr.title = meta["title"]
    session.flush()
    return repository, pr


def run_local_review(
    *,
    repo_path: str,
    base: str,
    head: str,
    llm_client=None,  # LLMClient; or pass `router`
    db_url: str | None = None,
    router=None,  # ModelRouter (real per-agent routing)
    budgeted: bool = False,  # enforce the cost caps against the local DB's spend
) -> tuple[int, str]:
    """Full offline review. Returns (review_id, markdown_report)."""
    from ido.repo_config import load_repo_config_local
    from ido.review.pipeline import run_pipeline
    from ido.review.report import render_report

    repo_dir = Path(repo_path).resolve()
    db_location = db_url or f"sqlite:///{repo_dir / '.ido' / 'local.db'}"
    (repo_dir / ".ido").mkdir(exist_ok=True)
    engine = create_engine(db_location, echo=False)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    pull_data, files_data, meta = collect_local_pr(str(repo_dir), base, head)
    # head-side contents of the changed files, so static analysis can scan them
    contents: dict[str, str] = {}
    for item in files_data:
        if item["status"] != "removed":
            try:
                contents[f"{item['filename']}@{meta['head_sha']}"] = _git(
                    str(repo_dir), "show", f"{meta['head_sha']}:{item['filename']}"
                )
            except (subprocess.CalledProcessError, UnicodeDecodeError):
                continue  # binary or vanished file: static stage skips it
    github = FakeGitHubClient(pull=pull_data, files=files_data, file_contents=contents)

    session = factory()
    try:
        from ido.llm.budget import BudgetGuard, budget_router
        from ido.llm.router import ModelRouter

        repo_name = f"local/{repo_dir.name}"
        repo_config = load_repo_config_local(str(repo_dir))
        repository, pr = _local_rows(session, repo_name=repo_name, meta=meta, base=base, head=head)
        job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=meta["head_sha"])
        session.add(job)
        session.commit()

        if router is None:
            if llm_client is None:
                raise ValueError("run_local_review needs llm_client or router")
            router = ModelRouter.single(llm_client)
        guard = None
        if budgeted:
            guard = BudgetGuard.for_job(session, review_job_id=job.id)
            router = budget_router(router, guard)

        result = run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repository,
            llm=router.default,
            github=github,
            post=False,
            repo_config=repo_config,
            router=router,
            budget=guard,
        )
        if guard is not None:
            guard.flush(session)
            session.commit()
        report = render_report(session, result.review_id or 0)
        return result.review_id or 0, report
    finally:
        session.close()
