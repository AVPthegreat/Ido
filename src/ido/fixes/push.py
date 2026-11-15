"""Branch push for approved fixes — the ONLY code mutation Ido ever performs.

Strictly scoped (plan Section 12 + Section 11 guardrails):
  - a brand-new ref `ido/fix/*` created from the PR head sha
  - one commit, one file, exact validated bytes
  - never an update/delete of an existing ref, never the PR branch

Branch protection on the GitHub side should restrict the App's push to
ido/fix/* (plan Section 12 note).
"""

from __future__ import annotations

import logging

from ido.core.errors import IdoError
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient

logger = logging.getLogger("ido.fixes.push")


_TEXT_MODES = {"100644", "100755"}


def file_mode(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, tree: str, path: str
) -> str:
    """The file's git mode at `tree` (walks one tree level per directory).

    A fix must not change a file's mode: writing 100644 over an executable
    script would silently drop its +x bit. Anything unexpected (a symlink, a
    submodule, a missing path, an API error) raises, and the approval fails
    with nothing pushed.
    """
    *dirs, name = path.split("/")
    sha = tree
    for part in dirs:
        entry = next(
            (e for e in github.get_tree(repo_full_name, sha) if e.get("path") == part), None
        )
        if entry is None or entry.get("type") != "tree":
            raise IdoError(f"{path}: directory {part!r} not found at the fix base")
        sha = entry["sha"]
    entry = next((e for e in github.get_tree(repo_full_name, sha) if e.get("path") == name), None)
    if entry is None or entry.get("mode") not in _TEXT_MODES:
        raise IdoError(f"{path}: not a regular file at the fix base")
    return str(entry["mode"])


def push_patch_branch(
    github: GitHubClient | FakeGitHubClient,
    *,
    repo_full_name: str,
    head_sha: str,
    branch: str,
    path: str,
    new_content: str,
    message: str,
    fallback_suffix: str = "",
) -> tuple[str, str]:
    """Create a new branch at head_sha with `path` replaced by new_content.

    Returns (commit sha, branch name). The file keeps its original mode. If
    `branch` already exists (an earlier fix of the same finding at the same
    head), the branch is created as `<branch>-<fallback_suffix>` instead; an
    existing ref is never updated. All writes go through the git data API;
    there is no clone, no force-push and no deletion in this path (the only
    delete is `delete_fix_branch`, for Ido's own ido/fix/* branch).
    """
    base_commit = github.get_commit(repo_full_name, head_sha)
    base_tree = base_commit.get("tree", {}).get("sha", "")
    mode = file_mode(github, repo_full_name, base_tree, path)
    blob_sha = github.create_blob(repo_full_name, new_content)
    tree = github.create_tree(
        repo_full_name,
        base_tree=base_tree,
        entries=[{"path": path, "mode": mode, "type": "blob", "sha": blob_sha}],
    )
    commit = github.create_commit(
        repo_full_name, message=message, tree=tree["sha"], parents=[head_sha]
    )
    try:
        github.create_ref(repo_full_name, f"refs/heads/{branch}", commit["sha"])
    except GitHubError as exc:
        if exc.status != 422 or not fallback_suffix:
            raise
        branch = f"{branch}-{fallback_suffix}"
        github.create_ref(repo_full_name, f"refs/heads/{branch}", commit["sha"])
    logger.info("pushed fix branch %s at %s", branch, commit["sha"])
    return commit["sha"], branch


def delete_fix_branch(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, branch: str, prefix: str
) -> bool:
    """Remove a fix branch Ido itself just created (cleanup after a failed PR open).

    Refuses anything outside the fix prefix, so this can never touch a
    developer's branch. Returns True when the branch is gone.
    """
    if not prefix or not branch.startswith(prefix):
        return False
    try:
        github.delete_ref(repo_full_name, f"heads/{branch}")
    except Exception:  # noqa: BLE001 - reported to the caller, never raised
        logger.warning("could not delete orphan fix branch %s", branch)
        return False
    return True
