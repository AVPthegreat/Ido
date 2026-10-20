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

from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient

logger = logging.getLogger("ido.fixes.push")


def push_patch_branch(
    github: GitHubClient | FakeGitHubClient,
    *,
    repo_full_name: str,
    head_sha: str,
    branch: str,
    path: str,
    new_content: str,
    message: str,
) -> str:
    """Create `branch` at head_sha with `path` replaced by new_content.

    Returns the new commit sha. All writes go through the git data API;
    there is no clone, no force-push, no deletion anywhere in this path.
    """
    base_commit = github.get_commit(repo_full_name, head_sha)
    base_tree = base_commit.get("tree", {}).get("sha", "")
    blob_sha = github.create_blob(repo_full_name, new_content)
    tree = github.create_tree(
        repo_full_name,
        base_tree=base_tree,
        entries=[{"path": path, "mode": "100644", "type": "blob", "sha": blob_sha}],
    )
    commit = github.create_commit(
        repo_full_name, message=message, tree=tree["sha"], parents=[head_sha]
    )
    github.create_ref(repo_full_name, f"refs/heads/{branch}", commit["sha"])
    logger.info("pushed fix branch %s at %s", branch, commit["sha"])
    return commit["sha"]
