"""GitHub client + App auth: pagination, rate-limit retry, JWT shape."""

from __future__ import annotations

import json

import httpx
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from ido.github.auth import GitHubAuthError, app_jwt
from ido.github.client import GitHubClient, GitHubError


def _client(handler) -> GitHubClient:
    return GitHubClient(
        pat_token="t",
        base_url="https://fake.local",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


class TestClient:
    def test_get_pull(self) -> None:
        gh = _client(lambda req: httpx.Response(200, json={"number": 7, "title": "t"}))
        assert gh.get_pull("o/r", 7)["number"] == 7

    def test_files_pagination_follows_pages(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            page = request.url.params.get("page", "1")
            if page == "1":
                return httpx.Response(200, json=[{"filename": f"f{i}.py"} for i in range(100)])
            return httpx.Response(200, json=[{"filename": "last.py"}])

        gh = _client(handler)
        files = gh.get_pull_files("o/r", 7)
        assert len(files) == 101

    def test_file_path_is_url_encoded(self) -> None:
        """'#', '?' or a space in a path must reach GitHub as part of the path:
        unencoded they cut the URL, GitHub answers 404 and a file looks deleted."""
        import base64

        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            content = base64.b64encode(b"x = 1\n").decode()
            return httpx.Response(200, json={"encoding": "base64", "content": content})

        gh = _client(handler)
        assert gh.get_file_contents("o/r", "src/a#b?c d.py", ref="abc123") == "x = 1\n"
        assert seen[0].raw_path == b"/repos/o/r/contents/src/a%23b%3Fc%20d.py?ref=abc123"

    def test_compare_commits(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200, json={"files": [{"filename": "a.py", "status": "removed"}]})

        gh = _client(handler)
        assert gh.compare_commits("o/r", "aaa", "bbb")["files"][0]["status"] == "removed"
        assert seen == ["/repos/o/r/compare/aaa...bbb"]

    def test_error_raises(self) -> None:
        gh = _client(lambda req: httpx.Response(404, json={"message": "Not Found"}))
        with pytest.raises(GitHubError) as excinfo:
            gh.get_pull("o/r", 7)
        assert excinfo.value.status == 404

    def test_post_review_payload(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["json"] = json.loads(request.content)
            return httpx.Response(200, json={"id": 123})

        gh = _client(handler)
        gh.post_review("o/r", 7, body="summary", comments=[{"path": "a", "line": 1, "body": "b"}])
        assert seen["json"]["event"] == "COMMENT"
        assert seen["json"]["comments"][0]["line"] == 1

    def test_rate_limit_retry_after_header(self, monkeypatch) -> None:
        monkeypatch.setattr("time.sleep", lambda *_: None)
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(
                    403, headers={"Retry-After": "1"}, json={"message": "rate limit"}
                )
            return httpx.Response(200, json=[{"filename": "a.py"}])

        gh = _client(handler)
        assert gh.get_pull_files("o/r", 7) == [{"filename": "a.py"}]
        assert calls["n"] == 2


@pytest.fixture(scope="module")
def rsa_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


class TestAppJWT:
    def test_jwt_shape_and_claims(self, rsa_key_pem: str) -> None:
        token = app_jwt("123456", rsa_key_pem)
        header = pyjwt.get_unverified_header(token)
        assert header["alg"] == "RS256"
        public = serialization.load_pem_private_key(
            rsa_key_pem.encode(), password=None
        ).public_key()
        claims = pyjwt.decode(token, public, algorithms=["RS256"])
        assert claims["iss"] == "123456"
        assert claims["exp"] - claims["iat"] <= 10 * 60

    def test_bad_key_raises_auth_error(self) -> None:
        with pytest.raises(GitHubAuthError):
            app_jwt("123", "not a pem key")
