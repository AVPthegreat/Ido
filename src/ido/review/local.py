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

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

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


def run_local_review(
    *,
    repo_path: str,
    base: str,
    head: str,
    llm_client,  # LLMClient
    db_url: str | None = None,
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
        repo_name = f"local/{repo_dir.name}"
        repo_config = load_repo_config_local(str(repo_dir))
        installation = Installation(installation_id=0, account_login="local", account_type="User")
        session.add(installation)
        session.flush()
        repository = Repository(
            github_repo_id=0, installation_id=installation.id, full_name=repo_name
        )
        session.add(repository)
        session.flush()
        pr = PullRequest(
            repository_id=repository.id,
            number=0,
            head_sha=meta["head_sha"],
            base_sha=meta["base_sha"],
            head_ref=head,
            base_ref=base,
            title=meta["title"],
        )
        session.add(pr)
        session.flush()
        job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=meta["head_sha"])
        session.add(job)
        session.commit()

        result = run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repository,
            llm=llm_client,
            github=github,
            post=False,
            repo_config=repo_config,
        )
        report = render_report(session, result.review_id or 0)
        return result.review_id or 0, report
    finally:
        session.close()
