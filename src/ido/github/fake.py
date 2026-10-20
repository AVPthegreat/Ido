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
        pull_by_call: list[dict] | None = None,  # successive get_pull results (staleness tests)
        files_by_call: list[list[dict]] | None = None,  # successive files fetches
        file_contents: dict[str, str] | None = None,  # path -> text (.ido.yml tests)
        post_review_errors: list[Exception] | None = None,  # raised by post_review, in order
    ) -> None:
        self._pull = pull or {}
        self._pull_by_call = list(pull_by_call or [])
        self._files = files or []
        self._files_by_call = list(files_by_call or [])
        self._file_contents = file_contents or {}
        self._post_review_errors = list(post_review_errors or [])
        self.calls: list[dict] = []

    def get_pull(self, repo_full_name: str, number: int) -> dict:
        self.calls.append({"op": "get_pull", "repo": repo_full_name, "number": number})
        if self._pull_by_call:
            if len(self._pull_by_call) > 1:
                return self._pull_by_call.pop(0)
            return self._pull_by_call[0]
        if not self._pull:
            raise AssertionError(
                f"FakeGitHubClient: no pull scripted for {repo_full_name}#{number}"
            )
        return self._pull

    def get_pull_files(
        self, repo_full_name: str, number: int, *, max_pages: int = 10
    ) -> list[dict]:
        self.calls.append({"op": "get_pull_files", "repo": repo_full_name, "number": number})
        if self._files_by_call:
            if len(self._files_by_call) > 1:
                return self._files_by_call.pop(0)
            return self._files_by_call[0]
        return list(self._files)

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str:
        self.calls.append({"op": "get_file_contents", "repo": repo_full_name, "path": path})
        if path not in self._file_contents:
            from ido.github.client import GitHubError

            raise GitHubError(404, "Not Found")
        return self._file_contents[path]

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
        if self._post_review_errors:
            raise self._post_review_errors.pop(0)
        return {"id": 42424242}

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        self.calls.append(
            {"op": "post_issue_comment", "repo": repo_full_name, "number": number, "body": body}
        )
        return {"id": 42424243}
