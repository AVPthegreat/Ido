"""Cross-lane gaps closed by the integrator.

- TEST-010: the LLM is unavailable -> graceful degradation, static findings
  are still posted and the PR summary says "static analysis only".
- Spec "Diff Ingestion Limits & Guardrails": a diff over 1,000 lines or 20
  files skips the agents (static analysis only + a summary note).
- IDO_STATIC_ONLY: a deployment with no LLM at all.
- A partial outage (one specialist down) still posts the other agents' review.
- Learnings suppression in the single pipeline (it was multi-only).
- The static `sql-concat` signal no longer fires on a parameterised `%s` query.
- The agent prompts explain the static-analysis block.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, Learning, Review
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM, LLMError
from tests.integration.test_pipeline_flow import LLM_RESPONSE, PULL, _seed
from tests.integration.test_static_tools import LLM_SQLI, _pr_with
from tests.static_support import added_patch, requires_semgrep, semgrep_bin

HEAD = PULL["head"]["sha"]


def _settings(monkeypatch: pytest.MonkeyPatch, pipeline: str, **env: str) -> None:
    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    monkeypatch.setenv("IDO_SEMGREP_BIN", semgrep_bin() or "/nonexistent/semgrep")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from ido.core.config import get_settings

    get_settings.cache_clear()


def _run(db_session, llm, files, contents, *, seed=None):
    from ido.review.pipeline import run_pipeline

    job, pr, repo = seed or _seed(db_session)
    gh = FakeGitHubClient(
        pull=PULL, files=files, file_contents={f"{p}@{HEAD}": t for p, t in contents.items()}
    )
    result = run_pipeline(db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=gh)
    db_session.expire_all()
    post = next(c for c in gh.calls if c["op"] == "post_review")
    return result, post, job


def _events(db_session, action: str) -> list[AuditEvent]:
    return list(db_session.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def _down(_call: dict) -> dict:
    raise LLMError("LLM call failed after 3 attempts: APIConnectionError: connection refused")


# --- TEST-010: LLM unavailable ------------------------------------------------


@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_llm_down_degrades_and_says_so(db_session, monkeypatch, pipeline: str) -> None:
    """Without Semgrep too: the review is posted (not crashed, not retried)."""
    _settings(monkeypatch, pipeline)
    files, contents = _pr_with("py_sqli")
    result, post, job = _run(db_session, FakeLLM(selector=_down), files, contents)

    assert result.posted
    review = db_session.get(Review, result.review_id)
    assert review.models["degraded"] == "static_only"
    assert "language model was unavailable" in post["body"]
    assert "static analysis only" in post["body"]
    # the internal error text stays in the audit trail, never on the PR
    assert "APIConnectionError" not in post["body"]
    (event,) = _events(db_session, "llm_unavailable")[:1]
    assert event.payload["code"] == "LLM_UNAVAILABLE"
    assert "APIConnectionError" in event.payload["error"]


@requires_semgrep
@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_llm_down_still_posts_static_findings(db_session, monkeypatch, pipeline: str) -> None:
    """Spec TEST-010: 'Graceful degradation, static findings still posted'."""
    _settings(monkeypatch, pipeline)
    files, contents = _pr_with("py_sqli")
    result, post, _ = _run(db_session, FakeLLM(selector=_down), files, contents)

    lines = {(c["path"], c["line"]) for c in post["comments"]}
    assert ("py_sqli/app.py", 13) in lines  # the Semgrep SQL injection
    body = next(c["body"] for c in post["comments"] if c["line"] == 13)
    assert "Found by Semgrep" in body
    assert "language model was unavailable" in post["body"]


def test_partial_outage_keeps_the_other_specialists(db_session, monkeypatch) -> None:
    _settings(monkeypatch, "multi")
    files, contents = _pr_with("py_sqli")

    def selector(call: dict) -> dict:
        system = call["system"]
        if "TriageAgent" in system:
            return {"pr_type": "code", "run_specialists": ["security", "correctness"]}
        if "SpecialistAgent" in system:
            if "Ido's security specialist" in system:
                raise LLMError("security model down")
            return {"findings": [], "summary": "nothing"}
        if "VerifierAgent" in system:
            n = len(re.findall(r"### \d+\. F-", call["user"]))
            return {
                "verdicts": [
                    {"index": i, "verdict": "CONFIRMED", "justification": "ok"}
                    for i in range(1, n + 1)
                ]
            }
        return {"summary": "judge", "decisions": []}

    result, post, _ = _run(db_session, FakeLLM(selector=selector), files, contents)
    review = db_session.get(Review, result.review_id)
    assert review.models["degraded"] == "partial"
    assert "Partial AI review: the security specialist(s) could not run" in post["body"]
    (event,) = _events(db_session, "llm_unavailable")
    assert event.payload["stage"] == "security specialist"


# --- diff-size overflow and static-only mode ------------------------------------


def _big_pr(n_files: int, lines_each: int) -> tuple[list[dict], dict[str, str]]:
    files, contents = [], {}
    for i in range(n_files):
        path = f"pkg/mod_{i}.py"
        text = "\n".join(f"VALUE_{j} = {j}" for j in range(lines_each)) + "\n"
        files.append({"filename": path, "status": "added", "patch": added_patch(path, text)})
        contents[path] = text
    return files, contents


@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_oversized_diff_skips_agents(db_session, monkeypatch, pipeline: str) -> None:
    """With chunked review off (IDO_CHUNKED_REVIEW=false; the single pipeline
    never chunks) the spec's static-only fallback is unchanged. Chunked review
    of big PRs: tests/integration/test_chunked_review.py."""
    _settings(monkeypatch, pipeline, IDO_CHUNKED_REVIEW="false")
    files, contents = _big_pr(21, 5)  # 21 files > the spec's 20-file limit
    llm = FakeLLM([LLM_RESPONSE])
    result, post, _ = _run(db_session, llm, files, contents)

    assert llm.calls == []  # no LLM call at all
    assert result.posted
    assert "over the full-review limit (1000 lines or 20 files)" in post["body"]
    assert "static analysis only" in post["body"]
    (event,) = _events(db_session, "diff_oversized")
    assert event.payload["files"] == 21 and event.payload["max_files"] == 20
    review = db_session.get(Review, result.review_id)
    assert review.models["degraded"] == "static_only"


def test_line_limit_and_lockfiles_do_not_count(db_session, monkeypatch) -> None:
    _settings(monkeypatch, "single", IDO_FULL_REVIEW_MAX_LINES="50")
    files, contents = _big_pr(1, 10)
    lock = "\n".join(f"line {j}" for j in range(500)) + "\n"
    files.append(
        {"filename": "package-lock.json", "status": "added", "patch": added_patch("x", lock)}
    )
    llm = FakeLLM([{"findings": [], "summary": "fine"}])
    _run(db_session, llm, files, contents)
    assert len(llm.calls) == 1  # a 500-line lockfile does not make the PR "too large"
    assert _events(db_session, "diff_oversized") == []


def test_static_only_mode_needs_no_llm(db_session, monkeypatch) -> None:
    _settings(monkeypatch, "multi", IDO_STATIC_ONLY="true")
    files, contents = _pr_with("py_sqli")
    llm = FakeLLM([])
    result, post, _ = _run(db_session, llm, files, contents)
    assert llm.calls == []
    assert "Static-analysis-only mode" in post["body"]
    assert _events(db_session, "static_only_mode")


def test_job_runner_static_only_does_not_need_a_key(db_session, monkeypatch) -> None:
    from ido.db.models import JobStatus, ReviewJob

    _settings(monkeypatch, "multi", IDO_STATIC_ONLY="true", IDO_LLM_API_KEY="")
    job, pr, repo = _seed(db_session)
    files, contents = _pr_with("py_sqli")
    gh = FakeGitHubClient(
        pull=PULL, files=files, file_contents={f"{p}@{HEAD}": t for p, t in contents.items()}
    )

    def no_router():
        raise AssertionError("build_router must not be called in static-only mode")

    monkeypatch.setattr("ido.review.jobs.build_router", no_router)
    monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repository: gh)
    from ido.review.jobs import run_review_job

    run_review_job(str(job.id))
    db_session.expire_all()
    assert db_session.get(ReviewJob, job.id).status == JobStatus.succeeded.value


# --- learnings in the single pipeline --------------------------------------------


def test_single_pipeline_applies_learnings(db_session, monkeypatch) -> None:
    from ido.verify.learnings import LINE_BUCKET, fingerprint

    _settings(monkeypatch, "single", IDO_STATIC_ENABLED="false")
    seed = _seed(db_session)
    _, _, repo = seed
    db_session.add(
        Learning(
            repository_id=repo.id,
            file_path=LLM_SQLI["file_path"],
            line_bucket=LLM_SQLI["line_start"] // LINE_BUCKET,
            fingerprint=fingerprint(LLM_SQLI["title"]),
            source="human",
            source_ref="F-HUMAN",
        )
    )
    db_session.commit()
    files, contents = _pr_with("py_sqli")
    llm = FakeLLM([{"findings": [LLM_SQLI], "summary": "1"}])
    result, post, _ = _run(db_session, llm, files, contents, seed=seed)

    assert post["comments"] == []
    row = db_session.scalar(select(Finding).where(Finding.title == LLM_SQLI["title"]))
    assert row.gate_status == "rejected"
    assert row.gate_reason["rejection"].startswith("learned suppression")
    assert _events(db_session, "learnings_suppressed")[0].payload == {"suppressed": 1}


# --- static signal false positive, prompts ---------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('cur.execute("SELECT id FROM orders LIMIT %s", (limit,))', False),
        ('cur.execute("SELECT * FROM u WHERE n = ?", (n,))', False),
        ("cur.execute('SELECT * FROM t WHERE a = %(a)s', {'a': a})", False),
        ('cur.execute(f"SELECT 1")', False),
        ('cursor.execute("SELECT * FROM users WHERE name = \'" + name + "\'")', True),
        ('cur.execute(f"SELECT * FROM t WHERE id = {uid}")', True),
        ('cur.execute("SELECT * FROM t WHERE id = %s" % uid)', True),
        ('cur.execute("SELECT * FROM t WHERE id = {}".format(uid))', True),
        ('cur.execute(base + "WHERE x")', True),
    ],
)
def test_sql_concat_signal(line: str, expected: bool) -> None:
    from ido.verify.static import SIGNALS

    assert bool(dict(SIGNALS)["sql-concat"].search(line)) is expected


@pytest.mark.parametrize("name", ["reviewer", "specialist"])
def test_agent_prompts_explain_the_static_block(name: str) -> None:
    from ido.llm.prompts import load_prompt

    text, version = load_prompt(name)
    assert version == "v2"
    assert "## Static-analysis evidence" in text
    assert '<untrusted_source name="static_analysis">' in text


# --- deployment: a missing GitHub App key is a configuration error ------------------


def test_missing_app_key_is_a_configuration_error(tmp_path, monkeypatch) -> None:
    """Found in the compose smoke test: a missing key file was retried 3 times."""
    from ido.core.config import get_settings
    from ido.core.errors import ConfigurationError
    from ido.github.auth import GitHubAuthError, InstallationTokenSource

    monkeypatch.setenv("IDO_GITHUB_APP_ID", "123")
    monkeypatch.setenv("IDO_GITHUB_PRIVATE_KEY_PATH", str(tmp_path / "missing.pem"))
    get_settings.cache_clear()
    with pytest.raises(ConfigurationError) as exc:
        InstallationTokenSource().token_for(42)
    assert isinstance(exc.value, GitHubAuthError)  # existing callers still catch it
    assert "private key file not found" in str(exc.value)
