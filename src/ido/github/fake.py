"""FakeGitHubClient — tests and `ido review-local` (no network, no posting).

Scripted data + recorded calls, same interface as GitHubClient.
"""

from __future__ import annotations


class FakeGitHubClient:
    def __init__(
        self,
        *,
        pull: dict | None = None,
        files: list[dict] | None = None,
    ) -> None:
        self._pull = pull or {}
        self._files = files or []
        self.calls: list[dict] = []

    def get_pull(self, repo_full_name: str, number: int) -> dict:
        self.calls.append({"op": "get_pull", "repo": repo_full_name, "number": number})
        if not self._pull:
            raise AssertionError(
                f"FakeGitHubClient: no pull scripted for {repo_full_name}#{number}"
            )
        return self._pull

    def get_pull_files(
        self, repo_full_name: str, number: int, *, max_pages: int = 10
    ) -> list[dict]:
        self.calls.append({"op": "get_pull_files", "repo": repo_full_name, "number": number})
        return list(self._files)

    def post_review(
        self,
        repo_full_name: str,
        number: int,
        *,
        body: str,
        comments: list[dict],
        event: str = "COMMENT",
    ) -> dict:
        self.calls.append(
            {
                "op": "post_review",
                "repo": repo_full_name,
                "number": number,
                "body": body,
                "comments": comments,
                "event": event,
            }
        )
        return {"id": 42424242}

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        self.calls.append(
            {"op": "post_issue_comment", "repo": repo_full_name, "number": number, "body": body}
        )
        return {"id": 42424243}
