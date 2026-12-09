"""GitHub REST client for the review loop: PR metadata, files/diff, review post.

Thin on purpose — the review pipeline only needs a few operations. Handles:
- auth: PAT (dev) or installation token (App), chosen at construction
- pagination for the files listing (per_page=100)
- rate-limit-aware backoff via backoff.py (Retry-After / reset header, jitter,
  per-installation write semaphore)
"""

from __future__ import annotations

import concurrent.futures
from typing import Any

import httpx

from ido.github.auth import GITHUB_API, get_token_source
from ido.github.backoff import request_with_backoff
from ido.github.render_guard import (
    guard,
    guard_check_output,
    guard_commit_message,
    guard_title,
)

# bounded one-shot reads (repository context): a few threads shared by the
# worker; an abandoned call keeps its thread only until httpx's own timeout
_BOUNDED_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ido-gh-bounded"
)


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status
        # set by search_code: the rate-limit headers of the failed response
        self.rate_remaining: int | None = None
        self.rate_reset: float | None = None


def _guarded_comments(comments: list[dict]) -> list[dict]:
    """Inline review comments, each body through the render guard (the last check)."""
    return [{**c, "body": guard(c["body"], where="inline_comment")} for c in comments]


def _int_header(resp: httpx.Response, name: str) -> int | None:
    raw = resp.headers.get(name)
    if raw is None:
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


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
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        is_write: bool = False,
        retry_server_errors: bool = True,
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"

        def do_request() -> httpx.Response:
            return self.http.request(method, url, headers=self._headers(), json=json_body)

        sem_key = (
            f"installation:{self.installation_id}" if self.installation_id is not None else "pat"
        )
        return request_with_backoff(
            do_request,
            is_write=is_write,
            sem_key=sem_key,
            retry_server_errors=retry_server_errors,
        )

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        is_write: bool = False,
        retry_server_errors: bool = True,
    ) -> Any:
        resp = self._request(
            method,
            path,
            json_body=json_body,
            is_write=is_write,
            retry_server_errors=retry_server_errors,
        )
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

    def _bounded(self, url: str, timeout: float) -> httpx.Response:
        """Headers (which may mint an installation token) and the request, all
        within `timeout` seconds of wall clock. httpx's own timeouts are per
        operation (connect, each read), so a slow trickle or a slow token mint
        could otherwise exceed it; the work runs on a small shared pool and is
        abandoned at the deadline."""

        def work() -> httpx.Response:
            headers = self._headers()
            return self.http.request("GET", url, headers=headers, timeout=httpx.Timeout(timeout))

        future = _BOUNDED_POOL.submit(work)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise GitHubError(599, f"no answer within {timeout:.1f}s") from exc

    def _get_once(self, path: str, *, timeout: float) -> Any:
        """One GET bounded by `timeout` in total: no retry, no rate-limit sleep.
        For optional enrichment (repository context) that must never hold a
        review up; a 403/429/5xx raises GitHubError at once."""
        resp = self._bounded(f"{self.base_url}{path}", timeout)
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:200])
        return resp.json()

    def get_file_contents_fast(
        self, repo_full_name: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> str:
        """Like get_file_contents, one attempt with a short timeout (see _get_once)."""
        import base64
        from urllib.parse import quote

        query = f"?ref={quote(ref, safe='')}" if ref else ""
        data = self._get_once(
            f"/repos/{repo_full_name}/contents/{quote(path, safe='/')}{query}", timeout=timeout
        )
        if not isinstance(data, dict):
            return ""  # a directory listing, not a file
        if data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8")
        return str(data.get("content", ""))

    def list_directory(
        self, repo_full_name: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> list[dict]:
        """Entries of one directory at `ref`: [{name, path, type, size}]. One
        attempt, no retry or sleep (see _get_once). A 404 raises."""
        from urllib.parse import quote

        query = f"?ref={quote(ref, safe='')}" if ref else ""
        data = self._get_once(
            f"/repos/{repo_full_name}/contents/{quote(path.strip('/'), safe='/')}{query}",
            timeout=timeout,
        )
        if not isinstance(data, list):
            return []  # a file, not a directory
        return [
            {
                "name": str(e.get("name", "")),
                "path": str(e.get("path", "")),
                "type": str(e.get("type", "")),
                "size": int(e.get("size") or 0),
            }
            for e in data
            if isinstance(e, dict)
        ]

    def search_code(
        self, repo_full_name: str, term: str, *, per_page: int = 20, timeout: float = 5.0
    ) -> dict:
        """GitHub code search for one term in one repository (default branch only).

        One attempt, never a retry or a sleep: code search has its own small
        rate limit (about 10 requests a minute) and is only an enrichment, so
        a limited or failed search must not slow a review down. Returns
        {"paths": [...], "remaining": int | None, "reset": float | None}; an
        error raises GitHubError carrying `rate_remaining` and `rate_reset`."""
        from urllib.parse import quote

        q = quote(f'"{term}" repo:{repo_full_name}', safe="")
        url = f"{self.base_url}/search/code?q={q}&per_page={max(1, min(per_page, 50))}"
        resp = self._bounded(url, timeout)
        remaining = _int_header(resp, "X-RateLimit-Remaining")
        reset = _int_header(resp, "X-RateLimit-Reset")
        if resp.status_code >= 400:
            err = GitHubError(resp.status_code, resp.text[:200])
            err.rate_remaining = remaining
            err.rate_reset = float(reset) if reset is not None else None
            raise err
        body = resp.json()
        items = body.get("items") if isinstance(body, dict) else None
        paths = [str(i["path"]) for i in (items or []) if isinstance(i, dict) and i.get("path")]
        return {
            "paths": paths,
            "remaining": remaining,
            "reset": float(reset) if reset is not None else None,
        }

    # --- write side ------------------------------------------------------

    def post_review(
        self,
        repo_full_name: str,
        number: int,
        *,
        body: str,
        comments: list[dict],  # [{path, line, body}]
        event: str = "COMMENT",
        commit_id: str = "",
    ) -> dict:
        """Create a review. Not idempotent: a 5xx is NOT resent here (GitHub may
        have created the review before failing); the caller decides (post_claim)."""
        json_body: dict = {
            "body": guard(body, where="review_summary"),
            "comments": _guarded_comments(comments),
            "event": event,
        }
        if commit_id:
            json_body["commit_id"] = commit_id  # the head the positions were built on
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/pulls/{number}/reviews",
            json_body=json_body,
            is_write=True,
            retry_server_errors=False,
        )

    def list_reviews(self, repo_full_name: str, number: int, *, max_pages: int = 10) -> list[dict]:
        """The PR's reviews, oldest first (post_claim looks for an unclear post)."""
        out: list[dict] = []
        for page in range(1, max_pages + 1):
            batch = self._request_json(
                "GET", f"/repos/{repo_full_name}/pulls/{number}/reviews?per_page=100&page={page}"
            )
            out.extend(batch)
            if len(batch) < 100:
                break
        return out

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
        """A completed check run on `head_sha` (GitHub App only: needs checks:write)."""
        body: dict = {
            "name": name,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": guard_check_output(output),
        }
        if external_id:
            body["external_id"] = external_id
        return self._request_json(
            "POST", f"/repos/{repo_full_name}/check-runs", json_body=body, is_write=True
        )

    def update_check_run(self, repo_full_name: str, check_run_id: int, *, output: dict) -> dict:
        """Edit an existing check run's title and summary (proof results).

        Only `output` is sent: GitHub keeps the status and conclusion, so the
        check is not re-run and its result does not change."""
        return self._request_json(
            "PATCH",
            f"/repos/{repo_full_name}/check-runs/{int(check_run_id)}",
            json_body={"output": guard_check_output(output)},
            is_write=True,
        )

    def list_review_comments(self, repo_full_name: str, number: int, review_id: int) -> list[dict]:
        """The inline comments of one posted review (proof results edit them)."""
        out: list[dict] = []
        for page in range(1, 4):
            batch = self._request_json(
                "GET",
                f"/repos/{repo_full_name}/pulls/{number}/reviews/{review_id}/comments"
                f"?per_page=100&page={page}",
            )
            out.extend(batch)
            if len(batch) < 100:
                break
        return out

    def update_review(self, repo_full_name: str, number: int, review_id: int, body: str) -> dict:
        """Edit the summary body of a posted review (the proof job's final count)."""
        return self._request_json(
            "PUT",
            f"/repos/{repo_full_name}/pulls/{number}/reviews/{review_id}",
            json_body={"body": guard(body, where="review_summary_edit")},
            is_write=True,
        )

    def update_review_comment(self, repo_full_name: str, comment_id: int, body: str) -> dict:
        return self._request_json(
            "PATCH",
            f"/repos/{repo_full_name}/pulls/comments/{comment_id}",
            json_body={"body": guard(body, where="inline_comment_edit")},
            is_write=True,
        )

    def reply_to_review_comment(
        self, repo_full_name: str, number: int, comment_id: int, body: str
    ) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/pulls/{number}/comments/{comment_id}/replies",
            json_body={"body": guard(body, where="comment_reply")},
            is_write=True,
        )

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/issues/{number}/comments",
            json_body={"body": guard(body, where="issue_comment")},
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

    def get_tarball(self, repo_full_name: str, ref: str, *, max_bytes: int) -> bytes:
        """The repository at `ref` as a gzipped tarball (proof-carrying findings).

        GitHub answers with a redirect to codeload; httpx drops the
        Authorization header on that cross-origin hop. The download stops
        with GitHubError(413) once it passes `max_bytes`.
        """
        from urllib.parse import quote

        url = f"{self.base_url}/repos/{repo_full_name}/tarball/{quote(ref, safe='')}"
        chunks: list[bytes] = []
        size = 0
        with self.http.stream(
            "GET",
            url,
            headers=self._headers(),
            follow_redirects=True,
            timeout=httpx.Timeout(60.0),
        ) as resp:
            if resp.status_code >= 400:
                raise GitHubError(resp.status_code, "tarball download failed")
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise GitHubError(413, f"repository archive exceeds {max_bytes} bytes")
                chunks.append(chunk)
        return b"".join(chunks)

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
            json_body={"message": guard_commit_message(message), "tree": tree, "parents": parents},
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
            json_body={
                "title": guard_title(title, where="pull_title"),
                "head": head,
                "base": base,
                "body": guard(body, where="pull_body"),
            },
            is_write=True,
        )

    def get_collaborator_permission(self, repo_full_name: str, username: str) -> str:
        data = self._request_json(
            "GET", f"/repos/{repo_full_name}/collaborators/{username}/permission"
        )
        return data.get("permission", "none")

    # --- production-error fixes (ido.prodfix) ------------------------------

    def get_branch_head(self, repo_full_name: str, branch: str) -> str:
        from urllib.parse import quote

        data = self._request_json(
            "GET", f"/repos/{repo_full_name}/branches/{quote(branch, safe='')}"
        )
        return str((data.get("commit") or {}).get("sha") or "")

    def blame_line(self, repo_full_name: str, sha: str, path: str, line: int) -> str:
        """The commit that last changed `path:line` at `sha` (GraphQL blame), or ""."""
        owner, name = repo_full_name.split("/", 1)
        query = (
            "query($owner:String!,$name:String!,$sha:GitObjectID!,$path:String!){"
            "repository(owner:$owner,name:$name){object(oid:$sha){... on Commit{"
            "blame(path:$path){ranges{startingLine endingLine commit{oid}}}}}}}"
        )
        data = self._request_json(
            "POST",
            "/graphql",
            json_body={
                "query": query,
                "variables": {"owner": owner, "name": name, "sha": sha, "path": path},
            },
        )
        obj = ((data.get("data") or {}).get("repository") or {}).get("object") or {}
        for rng in (obj.get("blame") or {}).get("ranges") or []:
            if int(rng.get("startingLine", 0)) <= line <= int(rng.get("endingLine", 0)):
                return str((rng.get("commit") or {}).get("oid") or "")
        return ""

    def list_commits(
        self, repo_full_name: str, *, sha: str, path: str = "", per_page: int = 5
    ) -> list[dict]:
        from urllib.parse import quote

        query = f"?sha={quote(sha, safe='')}&per_page={per_page}"
        if path:
            query += f"&path={quote(path, safe='/')}"
        return list(self._request_json("GET", f"/repos/{repo_full_name}/commits{query}"))

    def commit_pulls(self, repo_full_name: str, sha: str) -> list[dict]:
        """Pull requests that contain the commit (the merged PR that shipped it)."""
        return list(self._request_json("GET", f"/repos/{repo_full_name}/commits/{sha}/pulls"))

    def check_runs(self, repo_full_name: str, sha: str) -> list[dict]:
        data = self._request_json(
            "GET", f"/repos/{repo_full_name}/commits/{sha}/check-runs?per_page=100"
        )
        return list(data.get("check_runs") or [])

    def commit_statuses(self, repo_full_name: str, sha: str) -> list[dict]:
        """Legacy commit statuses (combined view: the latest state per context)."""
        data = self._request_json("GET", f"/repos/{repo_full_name}/commits/{sha}/status")
        return list(data.get("statuses") or [])

    def required_checks(self, repo_full_name: str, branch: str) -> list[str] | None:
        """Required status check names from branch protection; None when unreadable
        (no protection, or the App lacks the administration permission)."""
        from urllib.parse import quote

        resp = self._request(
            "GET",
            f"/repos/{repo_full_name}/branches/{quote(branch, safe='')}"
            "/protection/required_status_checks",
        )
        if resp.status_code >= 400:
            return None
        data = resp.json()
        names = list(data.get("contexts") or [])
        names += [c.get("context", "") for c in data.get("checks") or [] if c.get("context")]
        return sorted(set(names))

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
        """Merge only if the PR head is still exactly `sha` (GitHub answers 409 if not).

        The title and message become the merge commit's message. Both are always
        sent: without ``commit_message`` GitHub fills the body itself (for a
        squash, from the PR description), which could close an issue. Like
        every commit message neither can close or cross-reference an issue
        (``guard_commit_message``)."""
        commit_title = guard_commit_message(title, where="merge_commit_title")
        commit_message = guard_commit_message(message, where="merge_commit_message")
        return self._request_json(
            "PUT",
            f"/repos/{repo_full_name}/pulls/{number}/merge",
            json_body={
                "sha": sha,
                "merge_method": method,
                "commit_title": commit_title,
                "commit_message": commit_message,
            },
            is_write=True,
        )

    def download_tarball(self, repo_full_name: str, sha: str, *, max_bytes: int) -> bytes:
        """The repository at `sha` as a .tar.gz, streamed with a hard size cap.

        GitHub redirects to codeload.github.com; httpx drops the Authorization
        header on that cross-origin redirect (the redirect URL carries its own
        short-lived token).
        """
        url = f"{self.base_url}/repos/{repo_full_name}/tarball/{sha}"
        buf = bytearray()
        with self.http.stream(
            "GET", url, headers=self._headers(), follow_redirects=True, timeout=60
        ) as resp:
            if resp.status_code >= 400:
                raise GitHubError(resp.status_code, "tarball download failed")
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise GitHubError(413, f"repository tarball over {max_bytes} bytes")
        return bytes(buf)
