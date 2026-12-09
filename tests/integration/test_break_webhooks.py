"""Red team (docs/BREAK_REPORT.md): hostile webhook deliveries.

Bad and missing signatures, replay, oversized and chunked bodies, payloads
that are signed but not GitHub-shaped, unknown events, bot-issued commands,
and one delivery sent many times at once. Every answer is a clean 4xx or a
dedupe, never a 500, never two jobs for one delivery.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ido.db.models import Delivery, ReviewJob
from ido.github.webhook import compute_signature

URL = "/api/webhooks/github"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, db_session):
    enqueued: list[str] = []
    monkeypatch.setattr("ido.review.ingest.enqueue_review_job", lambda j: enqueued.append(j))
    from ido.api.app import app

    with TestClient(app) as c:
        yield c, enqueued


def _headers(body: bytes, *, event: str = "pull_request", delivery: str = "d-1") -> dict:
    return {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": compute_signature("test-secret", body),
    }


def _jobs(session) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(ReviewJob)) or 0


class TestSignatures:
    @pytest.mark.parametrize(
        "signature",
        [
            None,
            "",
            "sha256=",
            "sha256=" + "0" * 64,
            "sha1=" + "0" * 40,  # the old algorithm GitHub also sends
            "SHA256=abc",
            "sha256=" + "g" * 64,
            " " * 10,
        ],
    )
    def test_bad_or_missing_signature_is_401_and_stores_nothing(
        self, client, golden_webhook, db_session, signature
    ) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        headers = _headers(body)
        if signature is None:
            del headers["X-Hub-Signature-256"]
        else:
            headers["X-Hub-Signature-256"] = signature
        assert c.post(URL, content=body, headers=headers).status_code == 401
        assert enqueued == [] and _jobs(db_session) == 0
        assert db_session.scalar(select(func.count()).select_from(Delivery)) == 0

    def test_signature_of_another_body_is_refused(self, client, golden_webhook) -> None:
        c, _ = client
        body = json.dumps(golden_webhook).encode()
        tampered = body.replace(b'"opened"', b'"synchronize"')
        assert tampered != body
        assert c.post(URL, content=tampered, headers=_headers(body)).status_code == 401

    def test_signature_with_another_secret_is_refused(self, client, golden_webhook) -> None:
        c, _ = client
        body = json.dumps(golden_webhook).encode()
        headers = _headers(body)
        headers["X-Hub-Signature-256"] = compute_signature("wrong-secret", body)
        assert c.post(URL, content=body, headers=headers).status_code == 401


class TestReplayAndDuplicates:
    def test_replayed_delivery_is_a_duplicate(self, client, golden_webhook, db_session) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        assert c.post(URL, content=body, headers=_headers(body)).status_code == 202
        again = c.post(URL, content=body, headers=_headers(body))
        assert again.status_code == 200 and again.json() == {"status": "duplicate"}
        assert len(enqueued) == 1 and _jobs(db_session) == 1

    def test_one_delivery_sent_eight_times_at_once_makes_one_job(
        self, client, golden_webhook, db_session
    ) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(
                pool.map(
                    lambda _: c.post(URL, content=body, headers=_headers(body)).status_code,
                    range(8),
                )
            )
        assert all(code < 500 for code in codes), codes
        assert codes.count(202) == 1, codes
        assert len(enqueued) == 1 and _jobs(db_session) == 1


class TestHostileBodies:
    @pytest.fixture(autouse=True)
    def _small_cap(self, monkeypatch) -> None:
        monkeypatch.setenv("IDO_WEBHOOK_MAX_BODY_BYTES", "4096")
        from ido.core.config import get_settings

        get_settings.cache_clear()

    def test_oversized_body_is_413_before_anything_else(self, client, db_session) -> None:
        c, enqueued = client
        body = b'{"a": "' + b"x" * 10_000 + b'"}'
        resp = c.post(URL, content=body, headers=_headers(body))
        assert resp.status_code == 413
        assert enqueued == [] and _jobs(db_session) == 0

    def test_lying_content_length_is_413(self, client) -> None:
        c, _ = client
        body = b"{}"
        headers = {**_headers(body), "Content-Length": "999999999"}
        assert c.post(URL, content=body, headers=headers).status_code == 413

    def test_chunked_body_without_length_is_capped_while_reading(self, client) -> None:
        c, _ = client
        sent: list[int] = []

        def stream():
            for _ in range(1000):  # 1 MB total, cap 4 KB
                sent.append(1)
                yield b"x" * 1024

        resp = c.post(URL, content=stream(), headers=_headers(b"irrelevant"))
        assert resp.status_code == 413

    @pytest.mark.parametrize(
        "body",
        [b"[]", b'"pull_request"', b"42", b"null", b"\xff\xfe{}", b"{not json"],
    )
    def test_signed_non_object_payloads_are_400(self, client, body) -> None:
        c, _ = client
        resp = c.post(URL, content=body, headers=_headers(body))
        assert resp.status_code == 400, resp.text

    def test_signed_pull_request_without_installation_is_400(
        self, client, golden_webhook, db_session
    ) -> None:
        c, enqueued = client
        payload = dict(golden_webhook)
        payload.pop("installation", None)
        body = json.dumps(payload).encode()
        resp = c.post(URL, content=body, headers=_headers(body))
        assert resp.status_code == 400
        assert enqueued == [] and _jobs(db_session) == 0

    def test_unknown_event_is_ignored(self, client) -> None:
        c, enqueued = client
        body = b'{"action": "created"}'
        resp = c.post(URL, content=body, headers=_headers(body, event="star"))
        assert resp.status_code == 200 and resp.json()["status"] == "ignored"
        assert enqueued == []


class TestIssueComments:
    def _comment(self, *, body: str, user_type: str = "User", repository: bool = True) -> dict:
        payload: dict = {
            "action": "created",
            "issue": {"number": 7, "pull_request": {"url": "x"}},
            "comment": {"body": body, "user": {"login": "someone", "type": user_type, "id": 5}},
        }
        if repository:
            payload["repository"] = {"full_name": "org/repo", "id": 1}
        return payload

    def test_bot_comments_never_drive_a_fix_command(self, client) -> None:
        c, _ = client
        payload = self._comment(body="/ido approve FX-ABCDE", user_type="Bot")
        body = json.dumps(payload).encode()
        resp = c.post(URL, content=body, headers=_headers(body, event="issue_comment"))
        assert resp.status_code == 200
        assert resp.json() == {"status": "ignored", "reason": "bot comment"}

    def test_comment_without_repository_is_ignored_not_500(self, client) -> None:
        c, _ = client
        payload = self._comment(body="/ido review", repository=False)
        body = json.dumps(payload).encode()
        resp = c.post(URL, content=body, headers=_headers(body, event="issue_comment"))
        assert resp.status_code == 200 and resp.json()["status"] == "ignored"
