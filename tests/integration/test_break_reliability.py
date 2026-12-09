"""Red team (docs/BREAK_REPORT.md): the review when its dependencies fail.

Model timeout, GitHub 500 and rate limit, Redis down at the front door: a
review either finishes (degraded, and says so) or fails cleanly and visibly
(job row failed with the error, RQ retries, one public note at the end that
leaks no internals). Never a job stuck "running", never a lost delivery.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ido.db.models import (
    Delivery,
    Installation,
    JobStatus,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM, LLMError
from ido.llm.router import ModelRouter

SHA = "a" * 40
FILES = [
    {
        "filename": "src/app.py",
        "status": "modified",
        "patch": "@@ -1,2 +1,3 @@\n import os\n+import sys\n def a():",
    }
]
PULL = {
    "number": 7,
    "title": "t",
    "body": "",
    "state": "open",
    "head": {"sha": SHA, "ref": "f"},
    "base": {"sha": "0" * 40, "ref": "main"},
}


@pytest.fixture(autouse=True)
def _quiet(monkeypatch) -> None:
    monkeypatch.setenv("IDO_CONTEXT_SURROUNDING_LINES", "0")
    monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: False)
    from ido.core.config import get_settings

    get_settings.cache_clear()


def _job(session) -> ReviewJob:
    inst = Installation(installation_id=1, account_login="org", account_type="Organization")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/repo")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=7, head_sha=SHA, author_login="dev")
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=SHA)
    session.add(job)
    session.commit()
    return job


def _wire(monkeypatch, llm, gh) -> None:
    monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
    monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)


def _posted(gh: FakeGitHubClient) -> list[dict]:
    return [c for c in gh.calls if c["op"] in ("post_review", "post_issue_comment")]


def test_model_timeout_fails_cleanly_or_degrades_visibly(db_session, monkeypatch) -> None:
    from ido.review.jobs import run_review_job

    job = _job(db_session)
    llm = FakeLLM(selector=lambda call: (_ for _ in ()).throw(LLMError("Timeout: 60s")))
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    _wire(monkeypatch, llm, gh)
    try:
        run_review_job(str(job.id))
        raised = False
    except Exception:  # noqa: BLE001 - either outcome is acceptable, silence is not
        raised = True
    db_session.expire_all()
    row = db_session.get(ReviewJob, job.id)
    review = db_session.scalar(select(Review).where(Review.review_job_id == job.id))
    assert row.status != JobStatus.running.value
    if raised:
        assert row.status == JobStatus.failed.value and "LLMError" in (row.error or "")
    else:
        # degraded, posted, and it says so: never a silent all-clear
        assert review is not None and review.status == "posted"
        assert "degraded" in review.summary.lower()
        assert "found nothing worth your time" not in review.summary
        assert "not an all-clear" in review.summary


@pytest.mark.parametrize("status", [500, 502, 403])
def test_github_errors_fail_the_job_visibly_and_post_nothing(
    db_session, monkeypatch, status
) -> None:
    from ido.review.jobs import run_review_job

    job = _job(db_session)

    class Broken(FakeGitHubClient):
        def get_pull_files(self, repo_full_name, number):  # noqa: ANN001
            raise GitHubError(status, "API rate limit exceeded" if status == 403 else "boom")

    gh = Broken(pull=PULL, files=FILES)
    _wire(monkeypatch, FakeLLM([]), gh)
    with pytest.raises(GitHubError):
        run_review_job(str(job.id))  # raised: RQ retries it
    db_session.expire_all()
    row = db_session.get(ReviewJob, job.id)
    assert row.status == JobStatus.failed.value and "GitHubError" in row.error
    assert not [c for c in gh.calls if c["op"] == "post_review"]


class TestFailureNote:
    def _note(self, db_session, monkeypatch, error: str) -> str:
        from ido.review import jobs

        job = _job(db_session)
        job.error = error
        db_session.commit()
        sent: list[str] = []

        class Recorder:
            def __init__(self, **_kw) -> None: ...

            def post_issue_comment(self, repo, number, body):  # noqa: ANN001
                sent.append(body)
                return {"id": 1}

        monkeypatch.setattr("ido.github.client.GitHubClient", Recorder)
        jobs._post_failure_note(db_session, job)
        jobs._post_failure_note(db_session, job)  # at most once per (PR, commit)
        assert len(sent) == 1
        return sent[0]

    def test_internal_details_never_reach_the_pr(self, db_session, monkeypatch) -> None:
        body = self._note(
            db_session,
            monkeypatch,
            'OperationalError: connection to server at "10.0.3.7", port 5432 failed: '
            'FATAL: password authentication failed for user "ido_prod"',
        )
        assert "10.0.3.7" not in body and "ido_prod" not in body and "5432" not in body
        assert "an internal error" in body and "reference" in body

    def test_model_failure_is_named_without_its_text(self, db_session, monkeypatch) -> None:
        body = self._note(
            db_session, monkeypatch, "LLMError: provider said: invalid key sk-ant-xxxx"
        )
        assert "the AI model did not answer" in body and "sk-ant" not in body


def test_redis_down_at_the_front_door_keeps_the_delivery_redeliverable(
    db_session, monkeypatch, golden_webhook
) -> None:
    from ido.api.app import app
    from ido.github.webhook import compute_signature

    def down(job_id: str) -> str:
        raise ConnectionError("redis down")

    monkeypatch.setattr("ido.review.ingest.enqueue_review_job", down)
    body = json.dumps(golden_webhook).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "d-redis",
        "X-Hub-Signature-256": compute_signature("test-secret", body),
    }
    with TestClient(app) as c:
        assert c.post("/api/webhooks/github", content=body, headers=headers).status_code == 500
        db_session.expire_all()
        assert db_session.scalar(select(func.count()).select_from(Delivery)) == 0
        assert db_session.scalar(select(func.count()).select_from(ReviewJob)) == 0
        # Redis back: GitHub's redelivery (same GUID) is processed, not deduped away
        monkeypatch.setattr("ido.review.ingest.enqueue_review_job", lambda j: "rq")
        assert c.post("/api/webhooks/github", content=body, headers=headers).status_code == 202


def test_readyz_names_the_failure_without_internals(monkeypatch) -> None:
    from ido.api import deps

    class Boom(Exception):
        pass

    def connect():
        raise Boom('connection to server at "10.0.3.7", port 5432 failed: user "ido_prod"')

    monkeypatch.setattr(
        deps, "get_engine", lambda: type("E", (), {"connect": staticmethod(connect)})
    )
    health = deps.db_readiness()
    assert not health.ok and health.detail == "Boom"
    assert "10.0.3.7" not in health.detail and "ido_prod" not in health.detail


class TestSlowPostgres:
    def test_postgres_gets_a_connect_and_statement_timeout(self, monkeypatch) -> None:
        from ido.db.session import connect_args

        args = connect_args("postgresql+psycopg://u:p@db:5432/ido")
        assert args == {"connect_timeout": 5, "options": "-c statement_timeout=60000"}

    def test_timeouts_can_be_turned_off_and_sqlite_gets_none(self, monkeypatch) -> None:
        from ido.core.config import get_settings
        from ido.db.session import connect_args

        assert connect_args("sqlite:///x.db") == {}
        monkeypatch.setenv("IDO_DB_CONNECT_TIMEOUT_SECONDS", "0")
        monkeypatch.setenv("IDO_DB_STATEMENT_TIMEOUT_MS", "0")
        get_settings.cache_clear()
        assert connect_args("postgresql+psycopg://u:p@db/ido") == {}

    def test_the_engine_is_built_with_them(self, monkeypatch) -> None:
        from ido.db import session as db_session

        seen: dict = {}
        monkeypatch.setenv("IDO_DATABASE_URL", "postgresql+psycopg://u:p@db:5432/ido")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        monkeypatch.setattr(db_session, "_engine", None)
        monkeypatch.setattr(
            db_session, "create_engine", lambda url, **kw: seen.update(kw) or object()
        )
        db_session.get_engine()
        assert seen["connect_args"]["connect_timeout"] == 5


@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_model_down_never_turns_the_ido_check_green(db_session, monkeypatch, pipeline) -> None:
    """A required Ido check used to conclude `success` / "Ido: no issues" when the
    model was down: a PR could pass branch protection without being reviewed."""
    from ido.core.config import get_settings
    from ido.review.jobs import run_review_job

    monkeypatch.setenv("IDO_CHECK_RUN_ENABLED", "true")
    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    get_settings.cache_clear()
    job = _job(db_session)
    llm = FakeLLM(selector=lambda call: (_ for _ in ()).throw(LLMError("Timeout: 60s")))
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    _wire(monkeypatch, llm, gh)
    run_review_job(str(job.id))
    checks = [c for c in gh.calls if c["op"] == "create_check_run"]
    assert len(checks) == 1
    # neutral counts as a pass in branch protection too (review of PR #47)
    assert checks[0]["conclusion"] == "failure"
    assert checks[0]["output"]["title"] == "Ido: review incomplete"


def test_static_only_mode_is_a_choice_not_an_incomplete_review() -> None:
    from ido.review.check_run import build_check_run

    assert build_check_run([], incomplete=False).conclusion == "success"
    run = build_check_run([], incomplete=True)
    assert run.conclusion == "failure" and "not an all-clear" in run.summary
