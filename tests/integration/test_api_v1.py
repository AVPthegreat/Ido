"""Versioned REST API /api/v1 (TR-001): auth, RBAC, tenancy, errors, pagination,
the spec's endpoints, US-001/US-002/US-003/US-005/US-006 acceptance criteria,
and the spec's TEST-007 (dismiss stored + audited) and TEST-008 (403).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    EvalRun,
    Finding,
    Installation,
    PullRequest,
    Repository,
    ReviewJob,
)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter
    from ido.demo.seed import seed_demo

    limiter.reset()
    enqueued: list[str] = []
    monkeypatch.setattr("ido.api.v1.routes.enqueue_review_job", lambda j: enqueued.append(j))
    seed_demo(db_session)
    db_session.commit()
    with TestClient(app) as c:
        yield c, db_session, enqueued
    limiter.reset()


def _key(session, login: str, role: str, repos=None, scopes=None, days=None) -> str:
    from ido.api.v1.auth import create_api_key, create_user

    user = create_user(session, login, role, repos)
    _, token = create_api_key(session, user, scopes=scopes, expires_in_days=days)
    session.commit()
    return token


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _finding_id(session, key: str) -> int:
    return session.scalar(select(Finding.id).where(Finding.external_key == key))


def _pr_id(session, number: int) -> int:
    return session.scalar(select(PullRequest.id).where(PullRequest.number == number))


def _assert_error(resp, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["error"]["requestId"] == resp.headers["x-request-id"]


class TestAuth:
    def test_missing_key_is_401_in_spec_format(self, env) -> None:
        c, _, _ = env
        resp = c.get("/api/v1/repositories")
        _assert_error(resp, 401, "UNAUTHENTICATED")
        assert resp.headers["www-authenticate"] == "Bearer"

    def test_bad_key_401(self, env) -> None:
        c, s, _ = env
        token = _key(s, "alice", "VIEWER")
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        _assert_error(c.get("/api/v1/me", headers=_h(tampered)), 401, "UNAUTHENTICATED")
        _assert_error(c.get("/api/v1/me", headers=_h("ido_nope")), 401, "UNAUTHENTICATED")

    def test_key_stored_hashed_never_plaintext(self, env) -> None:
        _, s, _ = env
        from ido.db.models_human import ApiKey

        token = _key(s, "alice", "VIEWER")
        row = s.scalar(select(ApiKey))
        assert token not in (row.key_hash, row.prefix)
        assert len(row.key_hash) == 64 and token.startswith(f"ido_{row.prefix}_")

    def test_revoked_and_expired_keys(self, env) -> None:
        c, s, _ = env
        from ido.api.v1.auth import revoke_api_key
        from ido.db.models_human import ApiKey

        token = _key(s, "alice", "VIEWER")
        assert c.get("/api/v1/me", headers=_h(token)).status_code == 200
        revoke_api_key(s, s.scalar(select(ApiKey.prefix)))
        s.commit()
        _assert_error(c.get("/api/v1/me", headers=_h(token)), 401, "UNAUTHENTICATED")

        old = _key(s, "bob", "VIEWER", days=1)
        row = s.scalar(select(ApiKey).where(ApiKey.revoked_at.is_(None)))
        row.expires_at = (datetime.now(UTC) - timedelta(minutes=1)).replace(tzinfo=None)
        s.commit()
        _assert_error(c.get("/api/v1/me", headers=_h(old)), 401, "UNAUTHENTICATED")

    def test_me_reports_role_and_scopes(self, env) -> None:
        c, s, _ = env
        token = _key(s, "rev", "REVIEWER")
        body = c.get("/api/v1/me", headers=_h(token)).json()
        assert body["login"] == "rev" and body["role"] == "REVIEWER"
        assert body["scopes"] == ["read", "resolve"]
        assert body["allowedRepositories"] is None

    def test_key_scopes_cannot_exceed_role(self, env) -> None:
        _, s, _ = env
        with pytest.raises(ValueError):
            _key(s, "viewer", "VIEWER", scopes=["read", "resolve"])

    def test_narrowed_key_scope_applies(self, env) -> None:
        c, s, _ = env
        token = _key(s, "rev", "REVIEWER", scopes=["read"])
        resp = c.post(
            f"/api/v1/findings/{_finding_id(s, 'F-DEMQ1')}/resolve",
            json={"resolution": "DISMISSED", "reason": "not reachable"},
            headers=_h(token),
        )
        _assert_error(resp, 403, "INSUFFICIENT_SCOPE")

    def test_rate_limit_per_key(self, env, monkeypatch) -> None:
        c, s, _ = env
        monkeypatch.setenv("IDO_API_RATE_LIMIT_PER_MINUTE", "3")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        token = _key(s, "alice", "VIEWER")
        for _ in range(3):
            assert c.get("/api/v1/me", headers=_h(token)).status_code == 200
        resp = c.get("/api/v1/me", headers=_h(token))
        _assert_error(resp, 429, "RATE_LIMITED")
        assert int(resp.headers["retry-after"]) >= 1

    def test_auth_failures_rate_limited_per_ip(self, env, monkeypatch) -> None:
        c, _, _ = env
        monkeypatch.setenv("IDO_API_AUTH_FAILURES_PER_MINUTE", "2")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        for _ in range(2):
            assert c.get("/api/v1/me", headers=_h("ido_bad")).status_code == 401
        _assert_error(c.get("/api/v1/me", headers=_h("ido_bad")), 429, "RATE_LIMITED")


class TestTenancy:
    def test_repo_allowlist_hides_other_repos(self, env) -> None:
        c, s, _ = env
        token = _key(s, "pay", "REVIEWER", repos=["ido-demo/payments-api"])
        repos = c.get("/api/v1/repositories", headers=_h(token)).json()["data"]
        assert [r["fullName"] for r in repos] == ["ido-demo/payments-api"]
        prs = c.get("/api/v1/pull-requests", headers=_h(token)).json()["data"]
        assert {p["repository"]["fullName"] for p in prs} == {"ido-demo/payments-api"}

        # another tenant's PR and finding answer 404, not 403 (ids cannot be probed)
        _assert_error(
            c.get(f"/api/v1/pull-requests/{_pr_id(s, 7)}", headers=_h(token)), 404, "NOT_FOUND"
        )
        other = _finding_id(s, "F-DEMW1")
        _assert_error(c.get(f"/api/v1/findings/{other}", headers=_h(token)), 404, "NOT_FOUND")
        resp = c.post(
            f"/api/v1/findings/{other}/resolve",
            json={"resolution": "DISMISSED", "reason": "not my repo"},
            headers=_h(token),
        )
        _assert_error(resp, 404, "NOT_FOUND")
        found = c.get("/api/v1/findings?q=XSS", headers=_h(token)).json()["data"]
        assert found == []

    def test_restricted_key_must_scope_audit_queries(self, env) -> None:
        c, s, _ = env
        token = _key(s, "pay", "VIEWER", repos=["ido-demo/payments-api"])
        _assert_error(c.get("/api/v1/audit-events", headers=_h(token)), 403, "SCOPE_REQUIRED")
        ok = c.get(f"/api/v1/audit-events?pullRequestId={_pr_id(s, 42)}", headers=_h(token))
        assert ok.status_code == 200 and ok.json()["data"]


class TestRepositoriesAndPRs:
    def test_repositories_show_installation_status(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        body = c.get("/api/v1/repositories", headers=_h(token)).json()
        assert body["pagination"] == {"page": 1, "perPage": 25, "total": 2, "totalPages": 1}
        pay = next(r for r in body["data"] if r["fullName"] == "ido-demo/payments-api")
        assert pay["demo"] is True and pay["active"] is True
        assert pay["installation"]["status"] == "active"
        assert pay["installation"]["webhookActive"] is True
        assert pay["installation"]["lastEventAt"].endswith("Z")
        assert pay["pullRequestCount"] == 2
        assert pay["openFindingCount"] == 2  # Q1, Q2 open; Q3 resolved; Q4 dismissed

    def test_repository_search_and_pagination(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        page = c.get("/api/v1/repositories?perPage=1&page=2", headers=_h(token)).json()
        assert page["pagination"]["totalPages"] == 2 and len(page["data"]) == 1
        found = c.get("/api/v1/repositories?q=web", headers=_h(token)).json()["data"]
        assert [r["fullName"] for r in found] == ["ido-demo/web-frontend"]
        # LIKE wildcards are escaped
        assert c.get("/api/v1/repositories?q=%25", headers=_h(token)).json()["data"] == []

    def test_bad_query_param_is_400(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        _assert_error(
            c.get("/api/v1/repositories?perPage=0", headers=_h(token)), 400, "VALIDATION_ERROR"
        )

    def test_pull_requests_show_job_status_and_state(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        prs = {
            p["number"]: p for p in c.get("/api/v1/pull-requests", headers=_h(token)).json()["data"]
        }
        assert prs[42]["reviewState"] == "UNDER_HUMAN_REVIEW"
        assert prs[42]["latestJob"]["status"] == "succeeded"
        assert prs[42]["findingCounts"]["bySeverity"]["critical"] == 1
        assert prs[42]["findingCounts"]["open"] == 2
        assert prs[43]["reviewState"] == "AGENT_REVIEW_RUNNING"
        assert prs[8]["reviewState"] == "ANALYSIS_FAILED"
        # a VIEWER gets the failure category, never the raw error (BREAK_REPORT R11)
        assert prs[8]["latestJob"]["error"] == "the AI model did not answer"
        assert prs[7]["reviewState"] == "UNDER_HUMAN_REVIEW"
        assert prs[42]["htmlUrl"] == "https://github.com/ido-demo/payments-api/pull/42"

    def test_pull_request_filters(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        repo_id = s.scalar(select(Repository.id).where(Repository.full_name.like("%web%")))
        data = c.get(f"/api/v1/pull-requests?repositoryId={repo_id}", headers=_h(token)).json()
        assert {p["number"] for p in data["data"]} == {7, 8}
        by_num = c.get("/api/v1/pull-requests?q=%2342", headers=_h(token)).json()["data"]
        assert [p["number"] for p in by_num] == [42]
        by_title = c.get("/api/v1/pull-requests?q=refunds", headers=_h(token)).json()["data"]
        assert [p["number"] for p in by_title] == [42]

    def test_pull_request_detail_and_jobs(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        body = c.get(f"/api/v1/pull-requests/{_pr_id(s, 42)}", headers=_h(token)).json()
        assert body["number"] == 42 and body["latestReview"]["pipeline"] == "multi"
        assert body["jobs"][0]["status"] == "succeeded"
        assert body["jobs"][0]["durationSeconds"] == pytest.approx(42, abs=1)
        job = c.get(f"/api/v1/jobs/{body['jobs'][0]['id']}", headers=_h(token)).json()
        assert job["status"] == "succeeded"
        _assert_error(c.get("/api/v1/jobs/not-a-uuid", headers=_h(token)), 400, "VALIDATION_ERROR")
        _assert_error(c.get("/api/v1/pull-requests/999999", headers=_h(token)), 404, "NOT_FOUND")


class TestFindings:
    def test_aggregated_findings_with_provenance_and_explanation(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        data = c.get(f"/api/v1/pull-requests/{_pr_id(s, 42)}/findings", headers=_h(token)).json()
        keys = [f["key"] for f in data["data"]]
        assert keys[0] == "F-DEMQ1"  # critical first
        assert "F-DEMR1" not in keys  # gate-rejected excluded by default
        f = data["data"][0]
        assert f["source"] == {
            "kind": "agent",
            "name": "security-specialist",
            "agentType": "security",
            "model": "demo-model",
            "promptVersion": "specialist-v1",
            "toolVersion": None,
            "ruleId": None,
            "pipeline": "multi",
            "cwe": [],
            "contributors": [],
            "mergedInto": None,
        }
        assert f["explanation"].startswith("The refund lookup")
        assert f["evidence"]["quotes"] and f["evidence"]["verifier"]["verdict"] == "CONFIRMED"
        assert f["evidence"]["staticSignals"] == ["sql_string_concat"]
        assert f["suggestedFix"] and f["lineRange"] == [42, 43]
        assert {c["name"] for c in f["gateChecks"]} >= {"file_in_diff", "anchor_in_hunk"}
        assert f["status"] == "OPEN" and f["commentPosted"] is True

        rej = c.get(
            f"/api/v1/pull-requests/{_pr_id(s, 42)}/findings?includeRejected=true",
            headers=_h(token),
        ).json()["data"]
        r = next(x for x in rej if x["key"] == "F-DEMR1")
        assert r["gateStatus"] == "rejected" and "anchor_in_hunk" in r["gateReason"]

        dismissed = c.get(
            f"/api/v1/pull-requests/{_pr_id(s, 42)}/findings?status=DISMISSED", headers=_h(token)
        ).json()["data"]
        assert [x["key"] for x in dismissed] == ["F-DEMQ4"]
        assert dismissed[0]["lastResolution"]["reason"].startswith("Report runs nightly")
        open_ = c.get(
            f"/api/v1/pull-requests/{_pr_id(s, 42)}/findings?status=OPEN", headers=_h(token)
        ).json()["data"]
        assert {x["key"] for x in open_} == {"F-DEMQ1", "F-DEMQ2"}

    def test_static_tool_provenance_when_recorded(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        f = s.get(Finding, _finding_id(s, "F-DEMQ2"))
        f.evidence = {
            **f.evidence,
            "source": {"kind": "tool", "tool": "semgrep", "rule_id": "py.secrets", "version": "1"},
        }
        s.commit()
        body = c.get(f"/api/v1/findings/{f.id}", headers=_h(token)).json()
        assert body["source"]["kind"] == "tool" and body["source"]["name"] == "semgrep"
        assert body["source"]["ruleId"] == "py.secrets" and body["source"]["agentType"] is None

    def test_static_provenance_as_the_static_lane_records_it(self, env) -> None:
        """evidence.provenance (written by static/LLM fusion) drives the source tag."""
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        f = s.get(Finding, _finding_id(s, "F-DEMQ1"))
        f.evidence = {
            **f.evidence,
            "provenance": {
                "static": [
                    {
                        "tool": "semgrep",
                        "tool_version": "1.180.0",
                        "rule_id": "ido.python.sql-injection.string-built-query",
                        "cwe": ["CWE-89"],
                    }
                ],
                "agents": ["Security agent"],
                "sources": ["semgrep", "agent:Security agent"],
            },
        }
        merged = s.get(Finding, _finding_id(s, "F-DEMQ2"))
        merged.evidence = {**merged.evidence, "merged_into": "F-DEMQ1"}
        s.commit()
        src = c.get(f"/api/v1/findings/{f.id}", headers=_h(token)).json()["source"]
        assert src["kind"] == "tool" and src["name"] == "semgrep"
        assert src["toolVersion"] == "1.180.0" and src["cwe"] == ["CWE-89"]
        assert src["ruleId"] == "ido.python.sql-injection.string-built-query"
        assert src["contributors"] == [
            "Semgrep (ido.python.sql-injection.string-built-query, CWE-89)",
            "Security agent",
        ]
        other = c.get(f"/api/v1/findings/{merged.id}", headers=_h(token)).json()["source"]
        assert other["kind"] == "agent" and other["mergedInto"] == "F-DEMQ1"

    def test_agent_findings_grouped_raw(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        body = c.get(
            f"/api/v1/pull-requests/{_pr_id(s, 42)}/agent-findings", headers=_h(token)
        ).json()
        groups = {g["agent"]: g for g in body["groups"]}
        assert set(groups) == {
            "security-specialist",
            "correctness-specialist",
            "performance-specialist",
        }
        assert {f["key"] for f in groups["correctness-specialist"]["findings"]} == {
            "F-DEMQ3",
            "F-DEMR1",
        }
        empty = c.get(
            f"/api/v1/pull-requests/{_pr_id(s, 43)}/agent-findings", headers=_h(token)
        ).json()
        assert empty["groups"] == [] and empty["reviewId"] is None

    def test_finding_search(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        crit = c.get("/api/v1/findings?severity=critical", headers=_h(token)).json()
        assert [f["key"] for f in crit["data"]] == ["F-DEMQ1"]
        fp = c.get("/api/v1/findings?status=FALSE_POSITIVE", headers=_h(token)).json()["data"]
        assert [f["key"] for f in fp] == ["F-DEMW2"]
        by_file = c.get("/api/v1/findings?q=refunds.py", headers=_h(token)).json()["data"]
        assert {f["key"] for f in by_file} == {"F-DEMQ1", "F-DEMQ3"}


class TestResolveEndpoint:
    def test_reviewer_dismiss_is_stored_and_audited(self, env) -> None:  # TEST-007
        c, s, _ = env
        token = _key(s, "meera", "REVIEWER")
        fid = _finding_id(s, "F-DEMQ1")
        resp = c.post(
            f"/api/v1/findings/{fid}/resolve",
            json={
                "resolution": "DISMISSED",
                "reason": "False positive — value is validated upstream.",
            },
            headers=_h(token),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["finding"]["status"] == "DISMISSED"
        assert body["resolution"]["resolvedBy"] == "user:meera"
        assert body["resolution"]["via"] == "api"
        history = c.get(f"/api/v1/findings/{fid}/resolutions", headers=_h(token)).json()["data"]
        assert [h["resolution"] for h in history] == ["DISMISSED"]
        s.expire_all()
        ev = s.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "finding_dismissed", AuditEvent.entity_id == str(fid)
            )
        )
        assert ev.actor == "user:meera" and ev.payload["reason"].startswith("False positive")
        trail = c.get(f"/api/v1/pull-requests/{_pr_id(s, 42)}/audit", headers=_h(token)).json()
        assert trail["data"][0]["action"] == "finding_dismissed"

    def test_viewer_cannot_resolve(self, env) -> None:  # TEST-008
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        resp = c.post(
            f"/api/v1/findings/{_finding_id(s, 'F-DEMQ1')}/resolve",
            json={"resolution": "DISMISSED", "reason": "nope nope"},
            headers=_h(token),
        )
        _assert_error(resp, 403, "INSUFFICIENT_SCOPE")
        assert s.scalar(select(AuditEvent).where(AuditEvent.actor == "user:v")) is None

    def test_validation_and_conflicts(self, env) -> None:
        c, s, _ = env
        token = _key(s, "r", "REVIEWER")
        url = f"/api/v1/findings/{_finding_id(s, 'F-DEMQ3')}/resolve"  # already RESOLVED
        _assert_error(
            c.post(url, json={"resolution": "DISMISSED", "reason": "x y z"}, headers=_h(token)),
            409,
            "INVALID_TRANSITION",
        )
        _assert_error(
            c.post(url, json={"resolution": "REOPENED", "reason": ""}, headers=_h(token)),
            400,
            "REASON_REQUIRED",
        )
        _assert_error(
            c.post(url, json={"resolution": "MERGE", "reason": "x y z"}, headers=_h(token)),
            400,
            "VALIDATION_ERROR",
        )
        _assert_error(c.post(url, json={}, headers=_h(token)), 400, "VALIDATION_ERROR")
        rejected = f"/api/v1/findings/{_finding_id(s, 'F-DEMR1')}/resolve"
        _assert_error(
            c.post(
                rejected, json={"resolution": "DISMISSED", "reason": "x y z"}, headers=_h(token)
            ),
            422,
            "FINDING_NOT_ACTIONABLE",
        )
        ok = c.post(url, json={"resolution": "REOPENED", "reason": "regressed"}, headers=_h(token))
        assert ok.json()["finding"]["status"] == "OPEN"

    def test_write_rate_limit(self, env, monkeypatch) -> None:
        c, s, _ = env
        monkeypatch.setenv("IDO_API_WRITE_RATE_LIMIT_PER_MINUTE", "1")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        token = _key(s, "r", "REVIEWER")
        url = f"/api/v1/findings/{_finding_id(s, 'F-DEMQ1')}/resolve"
        body = {"resolution": "RESOLVED", "reason": "fixed it"}
        assert c.post(url, json=body, headers=_h(token)).status_code == 200
        _assert_error(c.post(url, json=body, headers=_h(token)), 429, "RATE_LIMITED")

    def test_oversized_body_413(self, env) -> None:
        c, s, _ = env
        token = _key(s, "r", "REVIEWER")
        url = f"/api/v1/findings/{_finding_id(s, 'F-DEMQ1')}/resolve"
        big = json.dumps({"resolution": "RESOLVED", "reason": "x" * 70_000})
        resp = c.post(url, content=big, headers={**_h(token), "Content-Type": "application/json"})
        _assert_error(resp, 413, "PAYLOAD_TOO_LARGE")


class TestReanalyze:
    def test_reanalyze_enqueues_and_audits(self, env) -> None:
        c, s, enqueued = env
        repo = s.scalar(select(Repository).where(Repository.full_name.like("%payments%")))
        repo.config = {}  # a real (non-demo) repository
        s.commit()
        token = _key(s, "r", "REVIEWER")
        resp = c.post(f"/api/v1/pull-requests/{_pr_id(s, 42)}/reanalyze", headers=_h(token))
        assert resp.status_code == 202, resp.text
        job = resp.json()["job"]
        assert job["status"] == "queued" and enqueued == [job["id"]]
        s.expire_all()
        ev = s.scalar(select(AuditEvent).where(AuditEvent.action == "reanalyze_requested"))
        assert ev.actor == "user:r"
        _assert_error(
            c.post(f"/api/v1/pull-requests/{_pr_id(s, 42)}/reanalyze", headers=_h(token)),
            409,
            "REVIEW_IN_PROGRESS",
        )

    def test_demo_and_viewer_refused(self, env) -> None:
        c, s, _ = env
        viewer = _key(s, "v", "VIEWER")
        reviewer = _key(s, "r", "REVIEWER")
        url = f"/api/v1/pull-requests/{_pr_id(s, 7)}/reanalyze"
        _assert_error(c.post(url, headers=_h(viewer)), 403, "INSUFFICIENT_SCOPE")
        _assert_error(c.post(url, headers=_h(reviewer)), 409, "DEMO_REPOSITORY")


class TestInstallation:
    def _post(self, c, signed_headers, event: str, payload: dict):
        body = json.dumps(payload).encode()
        return c.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={**signed_headers(body), "X-GitHub-Event": event},
        )

    def test_install_events_register_and_remove_repos(self, env, signed_headers) -> None:
        c, s, _ = env
        inst = {"id": 555, "account": {"login": "team-g66", "type": "Organization"}}
        resp = self._post(
            c,
            signed_headers,
            "installation",
            {
                "action": "created",
                "installation": inst,
                "repositories": [
                    {"id": 11, "full_name": "team-g66/sample"},
                    {"id": 12, "full_name": "team-g66/other"},
                ],
            },
        )
        assert resp.status_code == 200 and resp.json()["repositories_added"] == 2
        token = _key(s, "admin", "REPO_ADMIN")
        repos = c.get("/api/v1/repositories?q=team-g66", headers=_h(token)).json()["data"]
        assert {r["fullName"] for r in repos} == {"team-g66/sample", "team-g66/other"}
        assert repos[0]["installation"]["webhookActive"] is True

        self._post(
            c,
            signed_headers,
            "installation_repositories",
            {"action": "removed", "installation": inst, "repositories_removed": [{"id": 12}]},
        )
        self._post(c, signed_headers, "installation", {"action": "suspend", "installation": inst})
        s.expire_all()
        assert (
            s.scalar(select(Repository.is_active).where(Repository.github_repo_id == 12)) is False
        )
        assert s.scalar(select(Installation.status).where(Installation.installation_id == 555)) == (
            "suspended"
        )
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "installation_suspend"))

    def test_v1_webhook_rejects_bad_signature_in_spec_format(self, env) -> None:
        c, _, _ = env
        resp = c.post(
            "/api/v1/webhooks/github",
            content=b"{}",
            headers={
                "X-GitHub-Event": "installation",
                "X-GitHub-Delivery": "d-x",
                "X-Hub-Signature-256": "sha256=" + "0" * 64,
            },
        )
        _assert_error(resp, 401, "UNAUTHENTICATED")

    def test_install_callback_registers_verified_repos(self, env, monkeypatch) -> None:
        c, s, _ = env
        calls = []

        def fake_fetch(installation_id):
            calls.append(installation_id)
            return {"login": "team-g66", "type": "User"}, [
                {"id": 21, "full_name": "team-g66/demo-target", "default_branch": "trunk"}
            ]

        monkeypatch.setattr("ido.installations.service.fetch_installation_from_github", fake_fetch)
        token = _key(s, "admin", "REPO_ADMIN")
        resp = c.post(
            "/api/v1/repositories/install-callback",
            json={"installationId": 777, "setupAction": "install"},
            headers=_h(token),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert calls == [777]
        assert body["installation"]["account"] == "team-g66"
        assert [r["fullName"] for r in body["repositories"]] == ["team-g66/demo-target"]
        assert body["repositories"][0]["defaultBranch"] == "trunk"

    def test_install_callback_needs_admin_and_app_credentials(self, env) -> None:
        c, s, _ = env
        reviewer = _key(s, "r", "REVIEWER")
        admin = _key(s, "a", "REPO_ADMIN")
        url = "/api/v1/repositories/install-callback"
        _assert_error(
            c.post(url, json={"installationId": 1}, headers=_h(reviewer)), 403, "INSUFFICIENT_SCOPE"
        )
        # no IDO_GITHUB_APP_ID in tests: the server cannot verify, so it says so
        _assert_error(
            c.post(url, json={"installationId": 1}, headers=_h(admin)),
            503,
            "GITHUB_APP_NOT_CONFIGURED",
        )


class TestMetricsAndAudit:
    def test_summary(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        body = c.get("/api/v1/stats/summary", headers=_h(token)).json()
        assert body["repositories"] == 2 and body["pullRequests"] == 4
        assert body["jobsByStatus"] == {"succeeded": 2, "running": 1, "dead": 1}
        assert body["findings"]["total"] == 6
        assert body["findings"]["dismissed"] == 1 and body["findings"]["falsePositive"] == 1
        rates = {r["category"]: r for r in body["humanDismissalRateByCategory"]}
        assert rates["performance"]["dismissalRate"] == 1.0
        assert rates["correctness"]["dismissalRate"] == 0.0
        assert rates["security"]["dismissalRate"] is None
        assert body["recentActivity"][0]["actor"].startswith("user:")

    def test_benchmark_reads_eval_runs_and_flags_simulated(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        assert c.get("/api/v1/stats/benchmark", headers=_h(token)).json()["data"] == []
        s.add(
            EvalRun(
                harness_version="1",
                dataset_name="tiny",
                config_hash="abc",
                model="oracle",
                simulated=True,
                aggregate={"precision": 1.0, "recall": 1.0},
            )
        )
        s.commit()
        body = c.get("/api/v1/stats/benchmark", headers=_h(token)).json()
        assert body["targets"]["f1"] == 0.75
        assert body["data"][0]["simulated"] is True
        real_only = c.get(
            "/api/v1/stats/benchmark?includeSimulated=false", headers=_h(token)
        ).json()
        assert real_only["data"] == []

    def test_old_metrics_paths_are_aliases_of_stats(self, env) -> None:
        # Ad blockers block URLs containing "metrics"; the dashboard uses /stats, and the
        # old paths answer the same body for older clients.
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        for name in ("summary", "benchmark"):
            new = c.get(f"/api/v1/stats/{name}", headers=_h(token))
            old = c.get(f"/api/v1/metrics/{name}", headers=_h(token))
            assert new.status_code == old.status_code == 200
            assert new.json() == old.json()
            assert c.get(f"/api/v1/stats/{name}").status_code == 401

    def test_audit_filters(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        body = c.get(
            "/api/v1/audit-events?action=finding_resolved&perPage=5", headers=_h(token)
        ).json()
        assert body["pagination"]["total"] == 1
        assert body["data"][0]["payload"]["finding"] == "F-DEMQ3"


class TestHardening:
    def test_security_headers(self, env) -> None:
        c, s, _ = env
        token = _key(s, "v", "VIEWER")
        resp = c.get("/api/v1/me", headers=_h(token))
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in resp.headers["content-security-policy"]
        assert "content-security-policy" not in c.get("/docs").headers

    def test_openapi_documents_spec_paths(self, env) -> None:
        c, _, _ = env
        spec = c.get("/openapi.json").json()
        for path in (
            "/api/v1/repositories/install-callback",
            "/api/v1/repositories",
            "/api/v1/pull-requests",
            "/api/v1/pull-requests/{pr_id}",
            "/api/v1/webhooks/github",
            "/api/v1/pull-requests/{pr_id}/findings",
            "/api/v1/pull-requests/{pr_id}/agent-findings",
            "/api/v1/pull-requests/{pr_id}/reanalyze",
            "/api/v1/findings/{finding_id}/resolve",
        ):
            assert path in spec["paths"], path
        resolve = spec["paths"]["/api/v1/findings/{finding_id}/resolve"]["post"]
        assert "403" in resolve["responses"] and "409" in resolve["responses"]

    def test_legacy_admin_errors_unchanged(self, env) -> None:
        c, _, _ = env
        resp = c.get("/api/admin/audit")
        assert resp.status_code == 401 and resp.json() == {"detail": "missing bearer token"}


class TestJobErrorByRole:
    """BREAK_REPORT open item: the raw first line of job.error (internal host names,
    ports, DB users) went to every role. Only REPO_ADMIN sees it now."""

    RAW = 'OperationalError: connection to server at "db-internal.prod" (10.0.3.7), port 5432'

    def _failed_job(self, s) -> ReviewJob:
        job = ReviewJob(
            pull_request_id=_pr_id(s, 42), trigger="webhook", status="failed", error=self.RAW
        )
        s.add(job)
        s.commit()
        return job

    @pytest.mark.parametrize("role", ["VIEWER", "REVIEWER"])
    def test_non_admins_get_the_category(self, env, role) -> None:
        c, s, _ = env
        job = self._failed_job(s)
        token = _key(s, role.lower(), role)
        body = c.get(f"/api/v1/jobs/{job.id}", headers=_h(token)).json()
        assert body["error"] == "an internal error"
        pr = c.get(f"/api/v1/pull-requests/{job.pull_request_id}", headers=_h(token)).json()
        assert all("10.0.3.7" not in (j["error"] or "") for j in pr["jobs"])
        assert "db-internal" not in json.dumps(pr)

    def test_admin_gets_the_first_line(self, env) -> None:
        c, s, _ = env
        job = self._failed_job(s)
        token = _key(s, "boss", "REPO_ADMIN")
        body = c.get(f"/api/v1/jobs/{job.id}", headers=_h(token)).json()
        assert body["error"] == self.RAW
