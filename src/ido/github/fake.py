"""FakeGitHubClient — tests and `ido review-local` (no network, no posting).

Scripted data + recorded calls, same interface as GitHubClient.
"""

from __future__ import annotations

from ido.github.render_guard import (
    guard,
    guard_check_output,
    guard_commit_message,
    guard_title,
)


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
        compares: dict[str, dict] | None = None,  # "base...head" -> compare response
        # code search: term -> paths (repo context); a missing term finds nothing
        search_results: dict[str, list[str]] | None = None,
        search_error: Exception | None = None,  # raised by every search_code call
        file_modes: dict[str, str] | None = None,  # path -> git mode (default 100644)
        check_run_error: Exception | None = None,  # raised by every create_check_run call
    ) -> None:
        self._check_run_error = check_run_error
        self._search_results = search_results or {}
        self._search_error = search_error
        self._file_modes = file_modes or {}
        self._refs: set[str] = set()
        self._compares = compares or {}
        self._pull = pull or {}
        self._pull_by_call = list(pull_by_call or [])
        self._files = files or []
        self._files_by_call = list(files_by_call or [])
        self._file_contents = file_contents or {}
        self._post_review_errors = list(post_review_errors or [])
        self._permissions: dict[str, str] = {}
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
                # the same render guard as GitHubClient, so tests see what GitHub gets
                "body": guard(body, where="review_summary"),
                "comments": [
                    {**c, "body": guard(c["body"], where="inline_comment")} for c in comments
                ],
                "event": event,
            }
        )
        if self._post_review_errors:
            raise self._post_review_errors.pop(0)
        return {"id": 42424242}

    def create_check_run(
        self,
        repo_full_name: str,
        *,
        name: str,
        head_sha: str,
        conclusion: str,
        output: dict,
        external_id: str = "",
    ) -> dict:
        self.calls.append(
            {
                "op": "create_check_run",
                "repo": repo_full_name,
                "name": name,
                "head_sha": head_sha,
                "conclusion": conclusion,
                # the same render guard as GitHubClient
                "output": guard_check_output(output),
                "external_id": external_id,
            }
        )
        if self._check_run_error is not None:
            raise self._check_run_error
        return {"id": 77777777}

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        self.calls.append(
            {
                "op": "post_issue_comment",
                "repo": repo_full_name,
                "number": number,
                "body": guard(body, where="issue_comment"),
            }
        )
        return {"id": 42424243}

    # --- git data API (fix workflow) ---------------------------------------

    def compare_commits(self, repo_full_name: str, base: str, head: str) -> dict:
        self.calls.append(
            {"op": "compare_commits", "repo": repo_full_name, "base": base, "head": head}
        )
        key = f"{base}...{head}"
        if key in self._compares:
            return self._compares[key]
        from ido.github.client import GitHubError

        raise GitHubError(404, "Not Found")

    def get_commit(self, repo_full_name: str, sha: str) -> dict:
        self.calls.append({"op": "get_commit", "repo": repo_full_name, "sha": sha})
        return {"sha": sha, "tree": {"sha": f"tree-{sha[:8]}"}}

    def get_tree(self, repo_full_name: str, tree_sha: str) -> list[dict]:
        """Synthesised from file_modes/file_contents: tree shas encode the directory."""
        self.calls.append({"op": "get_tree", "repo": repo_full_name, "tree": tree_sha})
        prefix = tree_sha.split(":", 1)[1] if ":" in tree_sha else ""
        paths = set(self._file_modes) | {k.split("@", 1)[0] for k in self._file_contents}
        entries: dict[str, dict] = {}
        for path in paths:
            if prefix and not path.startswith(prefix + "/"):
                continue
            rest = path[len(prefix) + 1 :] if prefix else path
            name, _, tail = rest.partition("/")
            full = f"{prefix}/{name}" if prefix else name
            if tail:
                entries[name] = {"path": name, "mode": "040000", "type": "tree", "sha": f"t:{full}"}
            else:
                mode = self._file_modes.get(path, "100644")
                entries[name] = {"path": name, "mode": mode, "type": "blob", "sha": f"b:{full}"}
        return list(entries.values())

    def create_blob(self, repo_full_name: str, content: str) -> str:
        self.calls.append({"op": "create_blob", "repo": repo_full_name, "content": content})
        import hashlib

        return "blob-" + hashlib.sha1(content.encode()).hexdigest()[:10]

    def create_tree(self, repo_full_name: str, *, base_tree: str, entries: list[dict]) -> dict:
        self.calls.append(
            {
                "op": "create_tree",
                "repo": repo_full_name,
                "base_tree": base_tree,
                "entries": entries,
            }
        )
        return {"sha": f"tree-for-{base_tree}"}

    def create_commit(
        self, repo_full_name: str, *, message: str, tree: str, parents: list[str]
    ) -> dict:
        self.calls.append(
            {
                "op": "create_commit",
                "repo": repo_full_name,
                "message": guard_commit_message(message),
                "tree": tree,
                "parents": parents,
            }
        )
        return {"sha": f"commit-for-{tree}"}

    def create_ref(self, repo_full_name: str, ref: str, sha: str) -> dict:
        self.calls.append({"op": "create_ref", "repo": repo_full_name, "ref": ref, "sha": sha})
        if ref in self._refs:
            from ido.github.client import GitHubError

            raise GitHubError(422, "Reference already exists")
        self._refs.add(ref)
        return {"ref": ref, "sha": sha}

    def delete_ref(self, repo_full_name: str, ref: str) -> None:
        self.calls.append({"op": "delete_ref", "repo": repo_full_name, "ref": ref})
        self._refs.discard(f"refs/{ref}")

    def create_pull(
        self, repo_full_name: str, *, title: str, head: str, base: str, body: str
    ) -> dict:
        self.calls.append(
            {
                "op": "create_pull",
                "repo": repo_full_name,
                "title": guard_title(title, where="pull_title"),
                "head": head,
                "base": base,
                "body": guard(body, where="pull_body"),
            }
        )
        return {"number": 99, "html_url": f"https://github.com/{repo_full_name}/pull/99"}

    def get_collaborator_permission(self, repo_full_name: str, username: str) -> str:
        self.calls.append(
            {"op": "get_collaborator_permission", "repo": repo_full_name, "user": username}
        )
        return self._permissions.get(username, "none")

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str:
        self.calls.append(
            {"op": "get_file_contents", "repo": repo_full_name, "path": path, "ref": ref}
        )
        key = f"{path}@{ref}" if ref else path
        if key in self._file_contents:
            return self._file_contents[key]
        if path in self._file_contents:
            return self._file_contents[path]
        from ido.github.client import GitHubError

        raise GitHubError(404, "Not Found")

    def get_file_contents_fast(
        self, repo_full_name: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> str:
        return self.get_file_contents(repo_full_name, path, ref=ref)

    def list_directory(
        self, repo_full_name: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> list[dict]:
        """Directory entries derived from the scripted file contents."""
        self.calls.append(
            {"op": "list_directory", "repo": repo_full_name, "path": path, "ref": ref}
        )
        prefix = path.strip("/") + "/" if path.strip("/") else ""
        names: dict[str, str] = {}
        for key in self._file_contents:
            file_path, _, key_ref = key.partition("@")
            if ref and key_ref and key_ref != ref:
                continue
            if not file_path.startswith(prefix):
                continue
            rest = file_path[len(prefix) :]
            head, sep, _tail = rest.partition("/")
            names.setdefault(head, "dir" if sep else "file")
        if not names:
            from ido.github.client import GitHubError

            raise GitHubError(404, "Not Found")
        return [
            {"name": n, "path": prefix + n, "type": t, "size": 0} for n, t in sorted(names.items())
        ]

    def search_code(
        self, repo_full_name: str, term: str, *, per_page: int = 20, timeout: float = 5.0
    ) -> dict:
        self.calls.append({"op": "search_code", "repo": repo_full_name, "term": term})
        if self._search_error is not None:
            raise self._search_error
        paths = list(self._search_results.get(term, []))[:per_page]
        return {"paths": paths, "remaining": 9, "reset": None}
