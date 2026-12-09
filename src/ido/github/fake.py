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
        # raised by post_review AFTER the review landed (read timeout, 5xx after write)
        post_review_landed_errors: list[Exception] | None = None,
        list_reviews_error: Exception | None = None,  # raised by every list_reviews call
        compares: dict[str, dict] | None = None,  # "base...head" -> compare response
        # code search: term -> paths (repo context); a missing term finds nothing
        search_results: dict[str, list[str]] | None = None,
        search_error: Exception | None = None,  # raised by every search_code call
        file_modes: dict[str, str] | None = None,  # path -> git mode (default 100644)
        check_run_error: Exception | None = None,  # raised by every create_check_run call
        check_run_update_error: Exception | None = None,  # raised by every update_check_run
        update_comment_errors: list[Exception] | None = None,  # raised by update_review_comment
    ) -> None:
        self._check_run_error = check_run_error
        self._check_run_update_error = check_run_update_error
        self._update_comment_errors = list(update_comment_errors or [])
        # posted inline comments: review id -> [{id, path, line, body}] (edits apply here)
        self.review_comments: dict[int, list[dict]] = {}
        self.review_bodies: dict[int, str] = {}  # posted summary bodies (edits apply here)
        self._update_review_errors: list[Exception] = []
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
        self._post_review_landed_errors = list(post_review_landed_errors or [])
        self._list_reviews_error = list_reviews_error
        # every review that landed: {id, body, commit_id, user} (list_reviews)
        self.reviews: list[dict] = []
        self._permissions: dict[str, str] = {}
        self.calls: list[dict] = []
        # ido.prodfix scripting (set the attributes directly in tests)
        self.branch_heads: dict[str, str] = {}  # branch -> sha
        self.blame: dict[str, str] = {}  # "path:line" -> commit sha
        self.commits_by_path: dict[str, list[dict]] = {}  # path -> commits, newest first
        self.pulls_by_commit: dict[str, list[dict]] = {}  # sha -> PRs containing it
        self.check_runs_by_sha: dict[str, list[dict]] = {}
        # check runs this client created, by id, as they read NOW (after updates)
        self.check_runs_created: dict[int, dict] = {}
        self.statuses_by_sha: dict[str, list[dict]] = {}
        self.required: list[str] | None = None  # branch protection required checks
        self.merge_error: Exception | None = None
        self.created_pulls: list[dict] = []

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
        commit_id: str = "",
    ) -> dict:
        # the same render guard as GitHubClient, so tests see what GitHub gets
        body = guard(body, where="review_summary")
        comments = [{**c, "body": guard(c["body"], where="inline_comment")} for c in comments]
        self.calls.append(
            {
                "op": "post_review",
                "repo": repo_full_name,
                "number": number,
                "body": body,
                "comments": comments,
                "event": event,
                "commit_id": commit_id,
            }
        )
        if self._post_review_errors:
            raise self._post_review_errors.pop(0)
        review_id = 42424242 + len(self.review_comments)
        self.review_bodies[review_id] = body
        self.review_comments[review_id] = [
            {"id": review_id * 100 + i, **c} for i, c in enumerate(comments, start=1)
        ]
        head = commit_id or str((self._pull.get("head") or {}).get("sha", ""))
        self.reviews.append(
            {
                "id": review_id,
                "body": body,
                "commit_id": head,
                "user": {"login": "ido-test[bot]", "type": "Bot"},
            }
        )
        if self._post_review_landed_errors:
            raise self._post_review_landed_errors.pop(0)
        return {"id": review_id}

    def list_reviews(self, repo_full_name: str, number: int, *, max_pages: int = 10) -> list[dict]:
        self.calls.append({"op": "list_reviews", "repo": repo_full_name, "number": number})
        if self._list_reviews_error is not None:
            raise self._list_reviews_error
        return [dict(r) for r in self.reviews]

    def list_review_comments(self, repo_full_name: str, number: int, review_id: int) -> list[dict]:
        self.calls.append(
            {"op": "list_review_comments", "repo": repo_full_name, "review_id": review_id}
        )
        return [dict(c) for c in self.review_comments.get(review_id, [])]

    def update_review(self, repo_full_name: str, number: int, review_id: int, body: str) -> dict:
        body = guard(body, where="review_summary_edit")
        self.calls.append(
            {"op": "update_review", "repo": repo_full_name, "id": review_id, "body": body}
        )
        if self._update_review_errors:
            raise self._update_review_errors.pop(0)
        if review_id not in self.review_bodies:
            from ido.github.client import GitHubError

            raise GitHubError(404, "Not Found")
        self.review_bodies[review_id] = body
        return {"id": review_id, "body": body}

    def update_review_comment(self, repo_full_name: str, comment_id: int, body: str) -> dict:
        body = guard(body, where="inline_comment_edit")
        self.calls.append(
            {"op": "update_review_comment", "repo": repo_full_name, "id": comment_id, "body": body}
        )
        if self._update_comment_errors:
            raise self._update_comment_errors.pop(0)
        for comments in self.review_comments.values():
            for c in comments:
                if c["id"] == comment_id:
                    c["body"] = body
                    return dict(c)
        from ido.github.client import GitHubError

        raise GitHubError(404, "Not Found")

    def reply_to_review_comment(
        self, repo_full_name: str, number: int, comment_id: int, body: str
    ) -> dict:
        body = guard(body, where="comment_reply")
        self.calls.append(
            {"op": "reply_to_comment", "repo": repo_full_name, "id": comment_id, "body": body}
        )
        return {"id": comment_id + 1_000_000, "in_reply_to_id": comment_id, "body": body}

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
        self.check_runs_created[77777777] = {
            "name": name,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": guard_check_output(output),
        }
        return {"id": 77777777}

    def update_check_run(self, repo_full_name: str, check_run_id: int, *, output: dict) -> dict:
        """PATCH of the output only, like GitHubClient: conclusion untouched."""
        guarded = guard_check_output(output)
        self.calls.append(
            {
                "op": "update_check_run",
                "repo": repo_full_name,
                "id": check_run_id,
                "output": guarded,
            }
        )
        if self._check_run_update_error is not None:
            raise self._check_run_update_error
        run = self.check_runs_created.get(check_run_id)
        if run is None:
            from ido.github.client import GitHubError

            raise GitHubError(404, "check run not found")
        run["output"] = {**run["output"], **guarded}
        return {"id": check_run_id, **run}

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

    def get_tarball(self, repo_full_name: str, ref: str, *, max_bytes: int) -> bytes:
        """A gzipped tarball of every scripted `path@ref` file (GitHub layout:
        one top-level directory). No file at that ref -> 404."""
        import io
        import tarfile

        from ido.github.client import GitHubError

        self.calls.append({"op": "get_tarball", "repo": repo_full_name, "ref": ref})
        suffix = f"@{ref}"
        picked = {
            k[: -len(suffix)]: v for k, v in self._file_contents.items() if k.endswith(suffix)
        }
        if not picked:
            raise GitHubError(404, "Not Found")
        top = f"{repo_full_name.replace('/', '-')}-{ref[:7]}"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path, text in sorted(picked.items()):
                data = text.encode("utf-8")
                info = tarfile.TarInfo(f"{top}/{path}")
                info.size = len(data)
                info.mode = 0o755 if self._file_modes.get(path) == "100755" else 0o644
                tar.addfile(info, io.BytesIO(data))
        out = buf.getvalue()
        if len(out) > max_bytes:
            raise GitHubError(413, "archive too large")
        return out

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

    # --- production-error fixes (ido.prodfix) ------------------------------

    def get_branch_head(self, repo_full_name: str, branch: str) -> str:
        self.calls.append({"op": "get_branch_head", "repo": repo_full_name, "branch": branch})
        if branch not in self.branch_heads:
            from ido.github.client import GitHubError

            raise GitHubError(404, "Branch not found")
        return self.branch_heads[branch]

    def blame_line(self, repo_full_name: str, sha: str, path: str, line: int) -> str:
        self.calls.append({"op": "blame_line", "path": path, "line": line, "sha": sha})
        return self.blame.get(f"{path}:{line}", "")

    def list_commits(
        self, repo_full_name: str, *, sha: str, path: str = "", per_page: int = 5
    ) -> list[dict]:
        self.calls.append({"op": "list_commits", "path": path, "sha": sha})
        return list(self.commits_by_path.get(path, []))[:per_page]

    def commit_pulls(self, repo_full_name: str, sha: str) -> list[dict]:
        self.calls.append({"op": "commit_pulls", "sha": sha})
        return list(self.pulls_by_commit.get(sha, []))

    def check_runs(self, repo_full_name: str, sha: str) -> list[dict]:
        self.calls.append({"op": "check_runs", "sha": sha})
        return list(self.check_runs_by_sha.get(sha, []))

    def commit_statuses(self, repo_full_name: str, sha: str) -> list[dict]:
        self.calls.append({"op": "commit_statuses", "sha": sha})
        return list(self.statuses_by_sha.get(sha, []))

    def required_checks(self, repo_full_name: str, branch: str) -> list[str] | None:
        self.calls.append({"op": "required_checks", "branch": branch})
        return None if self.required is None else list(self.required)

    def merge_pull(
        self,
        repo_full_name: str,
        number: int,
        *,
        sha: str,
        method: str,
        title: str,
        message: str,
    ) -> dict:
        # the same render guard as GitHubClient; the body is always set, so
        # GitHub never fills it from the PR description
        title = guard_commit_message(title, where="merge_commit_title")
        message = guard_commit_message(message, where="merge_commit_message")
        assert message.strip(), "merge_pull must send its own commit message"
        self.calls.append(
            {
                "op": "merge_pull",
                "number": number,
                "sha": sha,
                "method": method,
                "title": title,
                "message": message,
            }
        )
        if self.merge_error is not None:
            raise self.merge_error
        return {"merged": True, "sha": f"merge-of-{sha[:12]}"}

    def download_tarball(self, repo_full_name: str, sha: str, *, max_bytes: int) -> bytes:
        """A GitHub-shaped tarball (one top-level dir) of the scripted files at `sha`."""
        import io
        import tarfile

        self.calls.append({"op": "download_tarball", "sha": sha})
        files: dict[str, str] = {}
        for key, text in self._file_contents.items():
            path, _, ref = key.partition("@")
            if not ref:
                files.setdefault(path, text)
        for key, text in self._file_contents.items():
            path, _, ref = key.partition("@")
            if ref == sha:
                files[path] = text
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path, text in sorted(files.items()):
                data = text.encode("utf-8")
                info = tarfile.TarInfo(f"owner-repo-{sha[:7]}/{path}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        out = buf.getvalue()
        if len(out) > max_bytes:
            from ido.github.client import GitHubError

            raise GitHubError(413, "tarball too big")
        return out
