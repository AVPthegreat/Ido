"""GitHub REST client for the review loop: PR metadata, files/diff, review post.

Thin on purpose — the review pipeline only needs three operations. Handles:
- auth: PAT (dev) or installation token (App), chosen at construction
- pagination for the files listing (per_page=100)
- one rate-limit backoff attempt on 403/429 honoring Retry-After
  (the full backoff module is a Phase 2 deliverable)
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from ido.github.auth import GITHUB_API, get_token_source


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

    def _request(self, method: str, path: str, *, json_body: dict | None = None) -> httpx.Response:
        url = f"{self.base_url}{path}"
        resp = self.http.request(method, url, headers=self._headers(), json=json_body)
        if resp.status_code in (403, 429) and resp.request.headers.get("Authorization"):
            # Rate limit or secondary limit: honor Retry-After once (Phase 2
            # replaces this with the full backoff module).
            retry_after = resp.headers.get("Retry-After") or resp.headers.get("X-RateLimit-Reset")
            if retry_after:
                try:
                    delay = float(retry_after)
                    if delay > 1e9:  # X-RateLimit-Reset is a unix timestamp
                        delay -= time.time()
                    time.sleep(min(max(delay, 1.0), 30.0))
                    resp = self.http.request(method, url, headers=self._headers(), json=json_body)
                except ValueError:
                    pass
        return resp

    def _request_json(self, method: str, path: str, *, json_body: dict | None = None) -> Any:
        resp = self._request(method, path, json_body=json_body)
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
        )

    def post_issue_comment(self, repo_full_name: str, number: int, body: str) -> dict:
        return self._request_json(
            "POST",
            f"/repos/{repo_full_name}/issues/{number}/comments",
            json_body={"body": body},
        )
