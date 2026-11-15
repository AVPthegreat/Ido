"""Repository context in the real pipeline: fake GitHub + fake LLM, sqlite."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import Finding, Installation, PullRequest, Repository, Review, ReviewJob
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.llm.router import ModelRouter

HEAD = "b" * 40
VIEWS_HEAD = """\
from app.auth import require_admin


def delete_user(request, user_id):
    user = load(user_id)
    user.delete()
    return ok()
"""
FILES = [
    {
        "filename": "app/views.py",
        "status": "modified",
        "patch": """\
@@ -3,7 +3,6 @@ from app.auth import require_admin


 def delete_user(request, user_id):
-    require_admin(request.user)
     user = load(user_id)
     user.delete()
     return ok()
""",
    }
]
AUTH = """\
def require_admin(user):
    if not user.is_admin:
        raise PermissionDenied("admins only")
"""
PULL = {
    "number": 3,
    "title": "Tidy views",
    "body": "",
    "state": "open",
    "head": {"sha": HEAD, "ref": "x"},
    "base": {"sha": "c" * 40, "ref": "main"},
}


def _finding(evidence: str, title: str) -> dict:
    return {
        "file_path": "app/views.py",
        "line_start": 5,
        "line_end": 6,
        "category": "security",
        "severity": "high",
        "title": title,
        "description": "delete_user no longer checks the caller is an admin (app/auth.py:1).",
        "evidence": [evidence],
        "suggested_fix": "Call require_admin(request.user) first.",
        "confidence": 0.9,
    }


RESPONSE = {
    "findings": [
        _finding("require_admin(request.user)", "Admin check removed from delete_user"),
        # quotes only the repo-context block: G0 must still reject it
        _finding('raise PermissionDenied("admins only")', "Quote from outside the diff"),
    ],
    "injection_flag": False,
    "summary": "x",
}


def _run(db_session, monkeypatch, *, ido_yml=None, env="true", llm=None):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("IDO_REPO_CONTEXT", env)
    monkeypatch.setenv("IDO_CONTEXT_SURROUNDING_LINES", "0")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    inst = Installation(installation_id=5, account_login="o", account_type="User")
    db_session.add(inst)
    db_session.flush()
    repo = Repository(github_repo_id=55, installation_id=inst.id, full_name="o/r")
    db_session.add(repo)
    db_session.flush()
    pr = PullRequest(repository_id=repo.id, number=3, head_sha=HEAD)
    db_session.add(pr)
    db_session.flush()
    job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=HEAD)
    db_session.add(job)
    db_session.commit()
    contents = {f"app/views.py@{HEAD}": VIEWS_HEAD, f"app/auth.py@{HEAD}": AUTH}
    if ido_yml is not None:
        contents[".ido.yml"] = ido_yml
    gh = FakeGitHubClient(
        pull=PULL,
        files=FILES,
        file_contents=contents,
        search_results={"require_admin": ["app/auth.py"]},
    )
    llm = llm or FakeLLM([RESPONSE])
    from ido.review.jobs import run_review_job

    monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
    monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repository: gh)
    run_review_job(str(job.id))
    db_session.expire_all()
    return llm, gh


class TestSinglePipeline:
    def test_context_reaches_the_reviewer_and_gate_stays_strict(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        llm, _gh = _run(db_session, monkeypatch)
        user = llm.calls[0]["user"]
        assert '<untrusted_source name="repo_context">' in user
        assert "def require_admin(user):" in user
        findings = {f.title: f for f in db_session.scalars(select(Finding))}
        assert findings["Admin check removed from delete_user"].gate_status == "passed"
        outside = findings["Quote from outside the diff"]
        assert outside.gate_status == "rejected"
        review = db_session.scalar(select(Review))
        meta = review.models["repo_context"]
        assert meta["enabled"] and meta["tokens"] > 0
        assert meta["extra_input_tokens"] == meta["tokens"]
        assert "app/auth.py" in meta["files"]

    def test_off_by_env(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        llm, gh = _run(db_session, monkeypatch, env="false")
        assert "repo_context" not in llm.calls[0]["user"]
        assert not [c for c in gh.calls if c["op"] == "search_code"]
        meta = db_session.scalar(select(Review)).models["repo_context"]
        assert meta["enabled"] is False and meta["extra_input_tokens"] == 0

    def test_off_by_ido_yml(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        llm, gh = _run(db_session, monkeypatch, ido_yml="repo_context: false\n")
        assert "repo_context" not in llm.calls[0]["user"]
        assert not [c for c in gh.calls if c["op"] == "search_code"]


def test_spend_api_reports_repo_context(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(db_session, monkeypatch)
    from fastapi.testclient import TestClient

    from ido.api.app import app
    from ido.api.v1.auth import create_api_key, create_user
    from ido.api.v1.ratelimit import limiter

    user = create_user(db_session, "root", "REPO_ADMIN", None)
    _, token = create_api_key(db_session, user)
    db_session.commit()
    limiter.reset()
    with TestClient(app) as c:
        body = c.get("/api/v1/stats/spend", headers={"Authorization": f"Bearer {token}"}).json()
    limiter.reset()
    reviews = body["reviews"]
    assert reviews["repoContextReviews"] == 1
    assert reviews["repoContextTokens"] > 0
    assert reviews["repoContextUsd"] > 0


def test_multi_triage_and_judge_skip_it_specialists_get_it(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    seen: dict[str, list[str]] = {}

    def selector(call: dict) -> dict:
        system = call["system"]
        for role in ("TriageAgent", "SpecialistAgent", "VerifierAgent", "JudgeAgent"):
            if role in system:
                seen.setdefault(role, []).append(call["user"])
        if "TriageAgent" in system:
            return {
                "pr_type": "code",
                "risk_areas": ["auth"],
                "run_specialists": ["correctness", "security"],
                "injection_flag": False,
            }
        if "SpecialistAgent" in system:
            return {"findings": [], "injection_flag": False, "summary": "clean"}
        if "VerifierAgent" in system:
            n = len(re.findall(r"### \d+\. ", call["user"]))
            return {
                "verdicts": [
                    {"index": i, "verdict": "CONFIRMED", "justification": "ok"}
                    for i in range(1, n + 1)
                ]
            }
        return {"summary": "none", "decisions": []}

    monkeypatch.setenv("IDO_PIPELINE", "multi")
    _run(db_session, monkeypatch, llm=FakeLLM(selector=selector))
    assert seen["TriageAgent"] and all("repo_context" not in u for u in seen["TriageAgent"])
    assert seen["SpecialistAgent"]
    assert all('<untrusted_source name="repo_context">' in u for u in seen["SpecialistAgent"])
    meta = db_session.scalar(select(Review)).models["repo_context"]
    assert meta["extra_input_tokens"] == meta["tokens"] * len(seen["SpecialistAgent"])
