"""Webhook + admin API integration: HMAC, dedupe, enqueue, auth, job reads."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import Delivery, Repository, ReviewJob


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, list[str]]:
    enqueued: list[str] = []
    monkeypatch.setattr(
        "ido.review.ingest.enqueue_review_job", lambda job_id: enqueued.append(job_id)
    )
    monkeypatch.setattr(
        "ido.api.routers.admin.enqueue_review_job", lambda job_id: enqueued.append(job_id)
    )
    import ido.db.models  # noqa: F401 - register tables
    from ido.api.app import app
    from ido.db.base import Base
    from ido.db.session import get_engine

    Base.metadata.create_all(get_engine())

    with TestClient(app) as c:
        yield c, enqueued


def _post_webhook(client: TestClient, payload: dict, headers: dict):
    body = json.dumps(payload).encode()
    return client.post("/api/webhooks/github", content=body, headers=headers)


class TestWebhookEndpoint:
    def test_ping_pong(self, client, signed_headers) -> None:
        c, _ = client
        resp = c.post(
            "/api/webhooks/github",
            content=b"{}",
            headers={**signed_headers(b"{}"), "X-GitHub-Event": "ping"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"status": "pong"}

    def test_bad_signature_rejected(self, client, golden_webhook) -> None:
        c, _ = client
        body = json.dumps(golden_webhook).encode()
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "d-1",
            "X-Hub-Signature-256": "sha256=" + "0" * 64,
        }
        assert c.post("/api/webhooks/github", content=body, headers=headers).status_code == 401

    def test_no_secret_configured_fails_closed(
        self, client, golden_webhook, signed_headers, monkeypatch
    ):
        c, _ = client
        monkeypatch.setenv("IDO_GITHUB_WEBHOOK_SECRET", "")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        body = json.dumps(golden_webhook).encode()
        resp = c.post("/api/webhooks/github", content=body, headers=signed_headers(body))
        assert resp.status_code == 503

    def test_opened_pr_is_enqueued(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        resp = _post_webhook(c, golden_webhook, signed_headers(body))
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]
        assert enqueued == [job_id]
        job = db_session.scalar(select(ReviewJob))
        assert str(job.id) == job_id
        assert db_session.scalar(select(Repository)).full_name == "ido-test-org/ido-test-repo"

    def test_duplicate_delivery_is_a_no_op(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        headers = signed_headers(body)
        first = _post_webhook(c, golden_webhook, headers)
        assert first.status_code == 202
        second = _post_webhook(c, golden_webhook, headers)  # same GUID
        assert second.status_code == 200
        assert second.json() == {"status": "duplicate"}
        assert len(enqueued) == 1
        assert len(list(db_session.scalars(select(Delivery)))) == 1
        assert len(list(db_session.scalars(select(ReviewJob)))) == 1

    def test_ignored_action_still_records_delivery(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        c, enqueued = client
        payload = {**golden_webhook, "action": "labeled"}
        body = json.dumps(payload).encode()
        resp = _post_webhook(c, payload, signed_headers(body))
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"
        assert enqueued == []
        assert db_session.scalar(select(Delivery)).action == "labeled"


class TestAdminEndpoints:
    def test_requires_token(self, client) -> None:
        c, _ = client
        assert c.get("/api/admin/jobs/00000000-0000-0000-0000-000000000000").status_code == 401

    def test_bad_token_forbidden(self, client) -> None:
        c, _ = client
        resp = c.get(
            "/api/admin/jobs/00000000-0000-0000-0000-000000000000",
            headers={"Authorization": "Bearer wrong"},
        )
        assert resp.status_code == 403

    def test_manual_trigger_and_job_read(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        _post_webhook(c, golden_webhook, signed_headers(body))  # seed repo+pr

        resp = c.post(
            "/api/admin/reviews",
            json={"repo": "ido-test-org/ido-test-repo", "pr_number": 7},
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]
        assert job_id in enqueued

        job_resp = c.get(
            f"/api/admin/jobs/{job_id}", headers={"Authorization": "Bearer test-admin-token"}
        )
        assert job_resp.status_code == 200
        data = job_resp.json()
        assert data["trigger"] == "manual"
        assert data["status"] == "queued"

    def test_manual_trigger_unknown_repo_404(self, client) -> None:
        c, _ = client
        resp = c.post(
            "/api/admin/reviews",
            json={"repo": "ghost/repo", "pr_number": 1},
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert resp.status_code == 404

    def test_review_read_after_pipeline(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        c, _ = client
        body = json.dumps(golden_webhook).encode()
        _post_webhook(c, golden_webhook, signed_headers(body))
        job = db_session.scalar(select(ReviewJob))
        job.status = "succeeded"

        # run the pipeline directly against the same DB to produce a review
        from ido.db.models import PullRequest
        from ido.github.fake import FakeGitHubClient
        from ido.llm.client import FakeLLM
        from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL

        pr = db_session.scalar(select(PullRequest))
        repo = db_session.scalar(select(Repository))
        from ido.review.pipeline import run_pipeline

        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([LLM_RESPONSE]),
            github=FakeGitHubClient(pull=PULL, files=FILES),
        )
        db_session.expire_all()

        resp = c.get("/api/admin/reviews/1", headers={"Authorization": "Bearer test-admin-token"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "posted"
        assert len(data["findings"]) == 3
        assert any(f["gate_status"] == "rejected" for f in data["findings"])


class TestPhase2Controls:
    def test_global_pause_drops_webhook_with_audit(
        self, client, golden_webhook, signed_headers, db_session, monkeypatch
    ) -> None:
        import ido.db.models as models

        c, enqueued = client
        monkeypatch.setenv("IDO_PAUSED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        try:
            body = json.dumps(golden_webhook).encode()
            resp = _post_webhook(c, golden_webhook, signed_headers(body))
            assert resp.status_code == 200
            assert resp.json()["status"] == "ignored"
            assert enqueued == []
            actions = [a.action for a in db_session.scalars(select(models.AuditEvent))]
            assert "paused_dropped" in actions
            assert db_session.scalar(select(models.ReviewJob)) is None
        finally:
            monkeypatch.delenv("IDO_PAUSED")
            get_settings.cache_clear()

    def test_manual_trigger_paused_503(self, client, monkeypatch) -> None:
        c, _ = client
        monkeypatch.setenv("IDO_PAUSED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        try:
            resp = c.post(
                "/api/admin/reviews",
                json={"repo": "ido-test-org/ido-test-repo", "pr_number": 1},
                headers={"Authorization": "Bearer test-admin-token"},
            )
            assert resp.status_code == 503
        finally:
            monkeypatch.delenv("IDO_PAUSED")
            get_settings.cache_clear()

    def test_deactivated_repo_rejected(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        import ido.db.models as models

        c, enqueued = client
        body = json.dumps(golden_webhook).encode()
        _post_webhook(c, golden_webhook, signed_headers(body))
        repo = db_session.scalar(select(models.Repository))
        repo.is_active = False
        db_session.commit()

        payload = {**golden_webhook, "action": "synchronize"}
        body2 = json.dumps(payload).encode()
        resp = _post_webhook(c, payload, signed_headers(body2))
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"
        assert len(enqueued) == 1  # only the first (pre-deactivation) job

        manual = c.post(
            "/api/admin/reviews",
            json={"repo": repo.full_name, "pr_number": 7},
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert manual.status_code == 409

    def test_audit_endpoint_filters(
        self, client, golden_webhook, signed_headers, db_session
    ) -> None:
        import ido.db.models as models

        c, _ = client
        body = json.dumps(golden_webhook).encode()
        _post_webhook(c, golden_webhook, signed_headers(body))

        resp = c.get(
            "/api/admin/audit?action=job_created",
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert resp.status_code == 200
        events = resp.json()["events"]
        assert len(events) == 1
        assert events[0]["action"] == "job_created"

        all_resp = c.get(
            "/api/admin/audit?limit=1000",
            headers={"Authorization": "Bearer test-admin-token"},
        )
        actions = [e["action"] for e in all_resp.json()["events"]]
        assert "job_created" in actions and "job_enqueued" in actions

        bad = c.get(
            "/api/admin/audit?job_id=not-a-uuid",
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert bad.status_code == 400
        _ = models
