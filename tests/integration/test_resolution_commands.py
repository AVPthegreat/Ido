"""`/ido resolve|dismiss|false-positive|reopen` through the signed webhook."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, PullRequest, Repository
from ido.db.models_human import FindingState, Resolution
from ido.github.fake import FakeGitHubClient
from ido.resolution.commands import parse_resolution_command


class TestParse:
    @pytest.mark.parametrize(
        ("body", "action", "target", "reason"),
        [
            (
                "/ido dismiss F-ABCDE validated upstream",
                "DISMISSED",
                "F-ABCDE",
                "validated upstream",
            ),
            ("/IDO Resolve f-abcde fixed in 3f2c", "RESOLVED", "F-ABCDE", "fixed in 3f2c"),
            (
                "lgtm\n/ido fp F-ABC12 not reachable\nthanks",
                "FALSE_POSITIVE",
                "F-ABC12",
                "not reachable",
            ),
            ("/ido false-positive F-ABC12 test data", "FALSE_POSITIVE", "F-ABC12", "test data"),
            ("/ido reopen F-ABC12 regressed", "REOPENED", "F-ABC12", "regressed"),
            ("/ido dismiss F-ABCDE", "DISMISSED", "F-ABCDE", ""),
            ("/ido dismiss please", "DISMISSED", "", "please"),
        ],
    )
    def test_parses(self, body, action, target, reason) -> None:
        cmd = parse_resolution_command(body)
        assert cmd is not None
        assert (cmd.action.value, cmd.target, cmd.reason) == (action, target, reason)

    @pytest.mark.parametrize(
        "body",
        ["", "dismiss F-ABCDE", "/ido dismissal F-ABCDE x", "/ido fix F-ABCDE", "/idodismiss F-A"],
    )
    def test_ignores(self, body) -> None:
        assert parse_resolution_command(body) is None


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch, db_session):
    from ido.api.app import app
    from ido.demo.seed import seed_demo

    seed_demo(db_session)
    db_session.commit()
    gh = FakeGitHubClient()
    gh._permissions["maintainer"] = "write"  # noqa: SLF001 - test scripting
    gh._permissions["reader"] = "read"  # noqa: SLF001
    monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repo: gh)
    with TestClient(app) as c:
        yield c, gh, db_session


def _comment(body: str, login: str, *, user_type: str = "User", pr_number: int = 42) -> dict:
    return {
        "action": "created",
        "issue": {"number": pr_number, "pull_request": {"url": "x"}},
        "comment": {"body": body, "user": {"login": login, "type": user_type}},
        "repository": {"id": 990_000_001, "full_name": "ido-demo/payments-api"},
        "installation": {"id": 990_001},
    }


def _post(client: TestClient, signed_headers, payload: dict):
    body = json.dumps(payload).encode()
    headers = {**signed_headers(body), "X-GitHub-Event": "issue_comment"}
    return client.post("/api/webhooks/github", content=body, headers=headers)


def _finding(session, key):
    session.expire_all()
    return session.scalar(select(Finding).where(Finding.external_key == key))


class TestCommandsViaWebhook:
    def test_writer_dismisses_with_reason(self, setup, signed_headers) -> None:
        c, gh, s = setup
        resp = _post(
            c, signed_headers, _comment("/ido dismiss F-DEMQ1 sanitised upstream", "maintainer")
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["finding_status"] == "DISMISSED"
        f = _finding(s, "F-DEMQ1")
        assert s.get(FindingState, f.id).status == "DISMISSED"
        res = s.scalar(select(Resolution).where(Resolution.finding_id == f.id))
        assert res.reason == "sanitised upstream" and res.via == "pr_comment"
        assert res.resolved_by == "user:maintainer"
        replies = [x for x in gh.calls if x["op"] == "post_issue_comment"]
        assert replies and "F-DEMQ1 dismissed by maintainer" in replies[-1]["body"]
        assert "/ido" not in replies[-1]["body"]  # never echo a runnable command

    def test_reader_refused_and_audited(self, setup, signed_headers) -> None:
        c, gh, s = setup
        resp = _post(c, signed_headers, _comment("/ido dismiss F-DEMQ1 noise", "reader"))
        assert resp.json() == {"status": "refused", "reason": "unauthorized"}
        f = _finding(s, "F-DEMQ1")
        assert s.get(FindingState, f.id) is None
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "resolution_unauthorized"))

    def test_pr_author_without_write_cannot_silence(self, setup, signed_headers) -> None:
        c, _, s = setup
        pr = s.scalar(select(PullRequest).where(PullRequest.number == 42))
        assert pr.author_login == "demo-dev-asha"
        resp = _post(c, signed_headers, _comment("/ido dismiss F-DEMQ1 meh", "demo-dev-asha"))
        assert resp.json()["status"] == "refused"

    def test_missing_reason_refused(self, setup, signed_headers) -> None:
        c, gh, s = setup
        resp = _post(c, signed_headers, _comment("/ido dismiss F-DEMQ1", "maintainer"))
        assert resp.json() == {"status": "refused", "reason": "REASON_REQUIRED"}
        assert "reason" in gh.calls[-1]["body"].lower()

    def test_unknown_finding(self, setup, signed_headers) -> None:
        c, _, _ = setup
        resp = _post(c, signed_headers, _comment("/ido resolve F-ZZZZZ fixed", "maintainer"))
        assert resp.json()["status"] == "ignored"

    def test_finding_from_other_pr_not_reachable(self, setup, signed_headers) -> None:
        c, _, _ = setup
        # F-DEMW1 belongs to ido-demo/web-frontend#7, not payments-api#42
        resp = _post(c, signed_headers, _comment("/ido resolve F-DEMW1 fixed", "maintainer"))
        assert resp.json()["status"] == "ignored"

    def test_bot_comments_ignored(self, setup, signed_headers) -> None:
        c, _, s = setup
        resp = _post(
            c, signed_headers, _comment("/ido dismiss F-DEMQ1 auto", "maintainer", user_type="Bot")
        )
        assert resp.json() == {"status": "ignored", "reason": "bot comment"}

    def test_fix_commands_still_routed(self, setup, signed_headers, monkeypatch) -> None:
        c, _, _ = setup
        seen = {}

        def fake_fix(session, github, **kw):
            seen.update(kw)
            return {"status": "ignored", "reason": "test"}

        monkeypatch.setattr("ido.fixes.service.handle_fix_command", fake_fix)
        resp = _post(c, signed_headers, _comment("/ido fix F-DEMQ1", "maintainer"))
        assert resp.json()["status"] == "ignored"
        assert seen["command"].name == "fix"

    def test_installation_last_event_stamped(self, setup, signed_headers) -> None:
        c, _, s = setup
        _post(c, signed_headers, _comment("hello", "maintainer"))
        s.expire_all()
        from ido.db.models import Installation

        inst = s.scalar(select(Installation).where(Installation.installation_id == 990_001))
        assert inst.last_event == "issue_comment.created"
        repo = s.scalar(select(Repository).where(Repository.full_name == "ido-demo/payments-api"))
        assert repo is not None
