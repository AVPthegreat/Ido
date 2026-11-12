"""IDO_CONTEXT_VIA_MCP: both pipelines gather agent context through MCP."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.core.config import get_settings
from ido.db.models import AuditEvent, Installation, Learning, PullRequest, Repository, ReviewJob
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.review.pipeline import run_pipeline

REPO = "org/repo"
HEAD = "c" * 40
PATCH = """\
@@ -1,2 +1,6 @@
 from app.db import cursor
+from app.helpers import normalise

+def find(name):
+    cursor.execute("SELECT * FROM u WHERE n = '" + normalise(name) + "'")
+    return cursor.fetchone()
"""
PULL = {
    "number": 3,
    "title": "find",
    "body": "",
    "head": {"sha": HEAD, "ref": "f"},
    "base": {"sha": "d" * 40, "ref": "main"},
}


def _seed(session):
    inst = Installation(installation_id=1, account_login="org", account_type="Organization")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name=REPO)
    session.add(repo)
    session.flush()
    session.add(
        Learning(
            repository_id=repo.id,
            file_path="app/find.py",
            line_bucket=0,
            fingerprint="missing docstring",
            source="verifier",
            source_ref="F-0",
        )
    )
    pr = PullRequest(repository_id=repo.id, number=3, head_sha=HEAD)
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=HEAD)
    session.add(job)
    session.commit()
    return job, pr, repo


def _github() -> FakeGitHubClient:
    return FakeGitHubClient(
        pull=PULL,
        files=[{"filename": "app/find.py", "status": "modified", "patch": PATCH}],
        file_contents={f"app/helpers.py@{HEAD}": "def normalise(s):\n    return s.strip()\n"},
    )


def _payloads(llm: FakeLLM) -> list[str]:
    return [c["user"] for c in llm.calls]


@pytest.fixture
def mcp_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDO_CONTEXT_VIA_MCP", "true")
    get_settings.cache_clear()


def test_single_pipeline_context_comes_through_mcp(db_session, mcp_on) -> None:
    job, pr, repo = _seed(db_session)
    llm = FakeLLM([{"findings": [], "summary": "ok"}])
    run_pipeline(
        db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=_github(), post=False
    )
    (user,) = _payloads(llm)
    assert '<untrusted_source name="related_file" path="app/helpers.py">' in user
    assert "def normalise(s):" in user
    assert "static_analysis_hits (trusted tool output" in user
    assert "app/find.py:5 rule=sql-concat" in user
    assert "repo_learnings_previously_rejected" in user and "missing docstring" in user

    built = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "context_built"))
    mcp = built.payload["mcp"]
    assert mcp["transport"] == "inprocess"  # fake GitHub source: never a child process
    assert mcp["errors"] == []
    assert mcp["related_files"] == ["app/helpers.py"]
    assert mcp["tools_called"][:3] == [
        "find_related_files",
        "get_static_findings",
        "get_repo_learnings",
    ]


def test_multi_pipeline_context_comes_through_mcp(db_session, mcp_on, monkeypatch) -> None:
    monkeypatch.setenv("IDO_PIPELINE", "multi")
    get_settings.cache_clear()
    job, pr, repo = _seed(db_session)

    def respond(call: dict) -> dict:
        system = call["system"]
        if "triage" in system.lower() and "run_specialists" in system:
            return {"pr_type": "code", "risk_areas": [], "run_specialists": ["security"]}
        if "verdicts" in system:
            return {"verdicts": []}
        if "decisions" in system:
            return {"summary": "", "decisions": []}
        return {"findings": [], "summary": ""}

    llm = FakeLLM(selector=respond)
    run_pipeline(
        db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=_github(), post=False
    )
    assert any("app/find.py:5 rule=sql-concat" in u for u in _payloads(llm))
    built = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "context_built"))
    assert built.payload["mcp"]["related_files"] == ["app/helpers.py"]


def test_mcp_failure_degrades_to_diff_only(db_session, mcp_on, monkeypatch) -> None:
    def boom(*a, **k):
        raise RuntimeError("server did not start")

    monkeypatch.setattr("ido.mcp.enrich._build_client", boom)
    job, pr, repo = _seed(db_session)
    llm = FakeLLM([{"findings": [], "summary": "ok"}])
    result = run_pipeline(
        db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=_github(), post=False
    )
    assert result.review_id is not None
    (user,) = _payloads(llm)
    assert "related_file" not in user and "static_analysis_hits" not in user
    built = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "context_built"))
    assert built.payload["mcp"]["errors"][0].startswith("session: RuntimeError")


def test_flag_off_by_default_no_mcp(db_session) -> None:
    job, pr, repo = _seed(db_session)
    llm = FakeLLM([{"findings": [], "summary": "ok"}])
    run_pipeline(
        db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=_github(), post=False
    )
    built = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "context_built"))
    assert "mcp" not in built.payload
    assert "static_analysis_hits" not in _payloads(llm)[0]
