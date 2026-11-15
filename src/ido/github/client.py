"""GitHub REST client for the review loop: PR metadata, files/diff, review post.

Thin on purpose — the review pipeline only needs a few operations. Handles:
- auth: PAT (dev) or installation token (App), chosen at construction
- pagination for the files listing (per_page=100)
- rate-limit-aware backoff via backoff.py (Retry-After / reset header, jitter,
  per-installation write semaphore)
"""

from __future__ import annotations

from typing import Any

import httpx

from ido.github.auth import GITHUB_API, get_token_source
from ido.github.backoff import request_with_backoff


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status


class GitHubClient:
    def __init__(
        self,
        *,
        installation_id: int | None = None,
        pat_token: str | None = None,
        base_url: str = GITHUB_API,
        http: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.installation_id = installation_id
        self._pat = pat_token
        self._http = http

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=30)
        return self._http

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._pat:
            headers["Authorization"] = f"Bearer {self._pat}"
        elif self.installation_id is not None:
            headers["Authorization"] = (
                f"Bearer {get_token_source().token_for(self.installation_id)}"
            )
        return headers

    def _request(
        self, method: str, path: str, *, json_body: dict | None = None, is_write: bool = False
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"

        def do_request() -> httpx.Response:
            return self.http.request(method, url, headers=self._headers(), json=json_body)

        sem_key = (
            f"installation:{self.installation_id}" if self.installation_id is not None else "pat"
        )
        return request_with_backoff(do_request, is_write=is_write, sem_key=sem_key)

    def _request_json(
        self, method: str, path: str, *, json_body: dict | None = None, is_write: bool = False
    ) -> Any:
        resp = self._request(method, path, json_body=json_body, is_write=is_write)
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:300])
        return resp.json()

    # --- read side -------------------------------------------------------

    def get_pull(self, repo_full_name: str, number: int) -> dict:
        return self._request_json("GET", f"/repos/{repo_full_name}/pulls/{number}")

    def get_pull_files(
        self, repo_full_name: str, number: int, *, max_pages: int = 10
    ) -> list[dict]:
        files: list[dict] = []
        page = 1
        while page <= max_pages:
            batch = self._request_json(
                "GET", f"/repos/{repo_full_name}/pulls/{number}/files?per_page=100&page={page}"
            )
            files.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return files

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str:
        """Decoded text of a file (used for .ido.yml). 404 raises GitHubError."""
        import base64
        from urllib.parse import quote

        query = f"?ref={quote(ref, safe='')}" if ref else ""
        # '#', '?', '%' or spaces in a path must not change the URL's meaning
        data = self._request_json(
            "GET", f"/repos/{repo_full_name}/contents/{quote(path, safe='/')}{query}"
        )
        if data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8")
        return data.get("content", "")

    # --- write side ------------------------------------------------------

    def post_review(
        self,
        repo_full_name: str,
        number: int,
        *,
        body: str,
        comments: list[dict],  # [{path, line, body}]
        event: str = "COMMENT",
    ) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/pulls/{number}/reviews",
            json_body={"body": body, "comments": comments, "event": event},
            is_write=True,
        )

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/issues/{number}/comments",
            json_body={"body": body},
            is_write=True,
        )

    # --- git data API (fix workflow: the ONLY writes Ido ever performs,
    # and only to new ido/fix/* refs, never to an author's branch) ----------

    def compare_commits(self, repo_full_name: str, base: str, head: str) -> dict:
        """GitHub's compare of two commits (files with status, previous_filename)."""
        from urllib.parse import quote

        return self._request_json(
            "GET",
            f"/repos/{repo_full_name}/compare/{quote(base, safe='')}...{quote(head, safe='')}",
        )

    def get_commit(self, repo_full_name: str, sha: str) -> dict:
        return self._request_json("GET", f"/repos/{repo_full_name}/git/commits/{sha}")

    def get_tree(self, repo_full_name: str, tree_sha: str) -> list[dict]:
        """One tree level: entries with path, mode, type, sha (fix pushes keep file modes)."""
        data = self._request_json("GET", f"/repos/{repo_full_name}/git/trees/{tree_sha}")
        return list(data.get("tree", []))

    def create_blob(self, repo_full_name: str, content: str) -> str:
        data = self._request_json(
            "POST",
            f"/repos/{repo_full_name}/git/blobs",
            json_body={"content": content, "encoding": "utf-8"},
            is_write=True,
        )
        return data["sha"]

    def create_tree(self, repo_full_name: str, *, base_tree: str, entries: list[dict]) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/git/trees",
            json_body={"base_tree": base_tree, "tree": entries},
            is_write=True,
        )

    def create_commit(
        self, repo_full_name: str, *, message: str, tree: str, parents: list[str]
    ) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/git/commits",
            json_body={"message": message, "tree": tree, "parents": parents},
            is_write=True,
        )

    def create_ref(self, repo_full_name: str, ref: str, sha: str) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/git/refs",
            json_body={"ref": ref, "sha": sha},
            is_write=True,
        )

    def delete_ref(self, repo_full_name: str, ref: str) -> None:
        """DELETE a ref like `heads/ido/fix/...` (only used to clean up Ido's own fix branch)."""
        from urllib.parse import quote

        resp = self._request(
            "DELETE",
            f"/repos/{repo_full_name}/git/refs/{quote(ref, safe='/')}",
            is_write=True,
        )
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:300])

    def create_pull(
        self, repo_full_name: str, *, title: str, head: str, base: str, body: str
    ) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/pulls",
            json_body={"title": title, "head": head, "base": base, "body": body},
            is_write=True,
        )

    def get_collaborator_permission(self, repo_full_name: str, username: str) -> str:
        data = self._request_json(
            "GET", f"/repos/{repo_full_name}/collaborators/{username}/permission"
        )
        return data.get("permission", "none")
