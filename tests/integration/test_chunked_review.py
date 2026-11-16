"""Chunked review of a PR over the single-pass limit, end to end through the
multi pipeline (fake GitHub, scripted fake LLM, sqlite): one posted review,
findings from several parts merged and deduped, the coverage summary, the
budget stop, incremental re-review and repeat suppression with chunks.

The limits are shrunk by env so a handful of small files makes a "big" PR.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Review, ReviewStatus
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.repo_config import RepoConfig, parse_repo_config
from tests.integration.test_incremental_review import SHA_A, SHA_B, _pull, _run, _seed

LOGIN = "\n".join(
    [
        "def login(user, password):",
        '    row = db.execute("SELECT * FROM users WHERE name = \'" + user + "\'")',
        "    return row is not None",
    ]
)
VIEWS = "\n".join(
    [
        "def delete_item(request, item_id):",
        "    item = Item.get(item_id)",
        "    item.delete()",
        "    return ok()",
    ]
)
ADMIN = "\n".join(
    [
        "def delete_user(request, user_id):",
        "    user = User.get(user_id)",
        "    user.delete()",
    ]
)


def _patch(path: str, text: str) -> dict:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return {
        "filename": path,
        "status": "added",
        "patch": f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n",
    }


def _filler(path: str, n: int = 6) -> dict:
    return _patch(path, "\n".join(f"VALUE_{i} = {i}" for i in range(n)))


BIG_PR = [
    _filler("docs/guide.md"),
    _patch("src/api/views.py", VIEWS),
    _filler("src/util/strings.py"),
    _patch("src/auth/login.py", LOGIN),
    _filler("tests/test_login.py"),
    _patch("src/admin/users.py", ADMIN),
    _filler("package-lock.json", 300),
    {"filename": "img/logo.png", "status": "added"},
]

SQLI = {
    "file_path": "src/auth/login.py",
    "line_start": 2,
    "line_end": 2,
    "category": "security",
    "severity": "critical",
    "title": "SQL injection through string concatenation",
    "description": "The user name is concatenated into the SQL statement.",
    "evidence": ["SELECT * FROM users WHERE name"],
    "confidence": 0.95,
}
NO_AUTHZ_VIEWS = {
    "file_path": "src/api/views.py",
    "line_start": 3,
    "line_end": 3,
    "category": "security",
    "severity": "high",
    "title": "Delete without a permission check",
    "description": "Any caller can delete any item.",
    "evidence": ["item.delete()"],
    "confidence": 0.9,
}
NO_AUTHZ_ADMIN = {
    **NO_AUTHZ_VIEWS,
    "file_path": "src/admin/users.py",
    "evidence": ["user.delete()"],
    "description": "Any caller can delete any user.",
}


def _diff_of(user: str) -> str:
    return user.split('<untrusted_source name="diff">', 1)[1].split("</untrusted_source>", 1)[0]


def _selector(call: dict) -> dict:
    system, user = call["system"], call["user"]
    if "TriageAgent" in system:
        return {"pr_type": "code", "run_specialists": ["correctness", "security"]}
    if "SpecialistAgent" in system:
        if "Ido's security specialist" not in system:
            return {"findings": [], "summary": "clean"}
        diff = _diff_of(user)
        found = []
        if "b/src/auth/login.py" in diff:
            found.append(SQLI)
        if "b/src/api/views.py" in diff:
            found.append(NO_AUTHZ_VIEWS)
        if "b/src/admin/users.py" in diff:
            found.append(NO_AUTHZ_ADMIN)
        return {"findings": found, "summary": "security"}
    if "VerifierAgent" in system:
        n = len(re.findall(r"### \d+\. F-", user))
        return {
            "verdicts": [
                {"index": i, "verdict": "CONFIRMED", "justification": "real"}
                for i in range(1, n + 1)
            ]
        }
    if "JudgeAgent" in system:
        keys = re.findall(r"- (F-[A-Z0-9]{5})", user)
        return {
            "summary": "Two security issues.",
            "decisions": [{"external_key": k, "post": True} for k in keys],
        }
    raise AssertionError(system[:80])


@pytest.fixture(autouse=True)
def _small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "IDO_PIPELINE": "multi",
        "IDO_SEMGREP_BIN": "/nonexistent/semgrep",
        "IDO_CONTEXT_SURROUNDING_LINES": "0",
        "IDO_FULL_REVIEW_MAX_FILES": "3",
        "IDO_CHUNK_FILES": "2",
        "IDO_CHUNK_LINES": "40",
    }.items():
        monkeypatch.setenv(key, value)
    from ido.core.config import get_settings

    get_settings.cache_clear()


def _events(session, action: str) -> list[AuditEvent]:
    return list(session.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def _post(gh: FakeGitHubClient) -> dict:
    posts = [c for c in gh.calls if c["op"] == "post_review"]
    assert len(posts) == 1  # ONE review for the whole PR
    return posts[0]


def test_big_pr_is_reviewed_in_parts_and_posted_once(db_session) -> None:
    pr, repo = _seed(db_session)
    llm = FakeLLM(selector=_selector)
    result, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=llm)

    assert result.posted
    post = _post(gh)
    body = post["body"]
    assert "Large PR, reviewed in parts" in body
    assert "over the single-pass limit (1000 lines or 3 files)" in body
    assert "**AI-reviewed:**" in body
    assert "Not for AI review" in body and "package-lock.json" in body and "img/logo.png" in body
    assert "over the full-review limit" not in body  # not the old static-only note
    # the security-sensitive part was reviewed first, with its test beside it
    planned = _events(db_session, "chunked_review_planned")[0].payload
    assert planned["chunks"][0]["files"][0] == "src/auth/login.py"
    assert "tests/test_login.py" in planned["chunks"][0]["files"]
    # findings from different parts, merged; the same root cause in two parts is one comment
    lines = sorted((c["path"], c["line"]) for c in post["comments"])
    assert ("src/auth/login.py", 2) in lines
    authz = [c for c in post["comments"] if "permission check" in c["body"]]
    assert len(authz) == 1 and "also appears at" in authz[0]["body"]
    # every specialist call saw only its own part's diff plus the overview
    for call in llm.calls:
        if "SpecialistAgent" in call["system"]:
            assert "pr_overview" in call["user"]
            assert len(re.findall(r"^diff --git", _diff_of(call["user"]), re.M)) <= 2
    assert review.models["chunked"]["parts"][0]["status"] == "reviewed"
    assert review.models["degraded"] is None
    assert review.models["incremental"]["truncated"] is False
    assert review.status == ReviewStatus.posted.value


def test_chunked_review_off_keeps_the_static_only_fallback(db_session, monkeypatch) -> None:
    pr, repo = _seed(db_session)
    llm = FakeLLM(selector=_selector)
    cfg = parse_repo_config("chunked_review: false\n")
    _, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=llm, cfg=cfg)
    assert llm.calls == []
    assert "over the full-review limit" in _post(gh)["body"]
    assert review.models["degraded"] == "static_only"


def test_max_review_chunks_from_ido_yml_defers_the_rest(db_session) -> None:
    pr, repo = _seed(db_session)
    cfg = parse_repo_config("max_review_chunks: 1\n")
    _, gh, review, _ = _run(
        db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=FakeLLM(selector=_selector), cfg=cfg
    )
    body = _post(gh)["body"]
    assert "over the chunked-review limits" in body
    assert len(review.models["chunked"]["chunks"]) == 1
    # files the AI never read: the next push gets a full review, not an incremental one
    assert review.models["incremental"]["truncated"] is True


def test_budget_stop_reviews_what_fits_and_says_what_was_left(db_session, monkeypatch) -> None:
    monkeypatch.setenv("IDO_LLM_PRICE_OVERRIDES", '{"fake-model": {"input": 1000, "output": 1000}}')
    monkeypatch.setenv("IDO_MAX_USD_PER_RUN", "0.0001")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    pr, repo = _seed(db_session)
    llm = FakeLLM(selector=_selector)
    _, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=llm, budget=True)
    assert llm.calls == []  # nothing fits: no money spent on a part that cannot finish
    body = _post(gh)["body"]
    assert "AI review did not run: the review budget was reached" in body
    assert "Static analysis only, the review budget was reached" in body
    assert review.models["degraded"] == "static_only"


def test_small_pr_is_unchanged(db_session) -> None:
    pr, repo = _seed(db_session)
    llm = FakeLLM(selector=_selector)
    small = [BIG_PR[3], BIG_PR[1]]
    _, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=small, llm=llm)
    assert _events(db_session, "chunked_review_planned") == []
    assert "chunked" not in review.models
    assert "Large PR" not in _post(gh)["body"]
    for call in llm.calls:
        assert "pr_overview" not in call["user"] and "part 1 of" not in call["user"]


def test_next_push_after_a_full_chunked_review_is_incremental(db_session) -> None:
    pr, repo = _seed(db_session)
    _, _, first, _ = _run(
        db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=FakeLLM(selector=_selector)
    )
    assert first.models["chunked"] and first.models["incremental"]["truncated"] is False

    views_b = _patch("src/api/views.py", VIEWS + "\n    log('deleted')")
    files_b = [views_b if f["filename"] == "src/api/views.py" else f for f in BIG_PR]
    compare = {
        "status": "ahead",
        "ahead_by": 1,
        "total_commits": 1,
        "commits": [{"sha": SHA_B, "parents": [{"sha": SHA_A}]}],
        "files": [
            {
                "filename": "src/api/views.py",
                "status": "modified",
                "patch": "@@ -4,1 +4,2 @@\n     return ok()\n+    log('deleted')",
            }
        ],
    }
    llm = FakeLLM(selector=_selector)
    _, gh, second, _ = _run(
        db_session,
        pr,
        repo,
        sha=SHA_B,
        files=files_b,
        llm=llm,
        compares={f"{SHA_A}...{SHA_B}": compare},
    )
    assert second.models["incremental"]["mode"] == "incremental"
    # one small file changed: a normal single-pass review of that hunk, not chunks
    assert "chunked" not in second.models
    for call in llm.calls:
        assert "b/src/auth/login.py" not in call["user"]


def test_repeats_are_not_reposted_across_chunked_reviews(db_session) -> None:
    pr, repo = _seed(db_session)
    _, gh1, _, _ = _run(
        db_session, pr, repo, sha=SHA_A, files=BIG_PR, llm=FakeLLM(selector=_selector)
    )
    first_count = len(_post(gh1)["comments"])
    assert first_count >= 2
    # a force-push (no compare): a full chunked review again, same findings
    _, gh2, second, _ = _run(
        db_session, pr, repo, sha=SHA_B, files=BIG_PR, llm=FakeLLM(selector=_selector)
    )
    post = _post(gh2)
    assert post["comments"] == []
    assert f"Still open from earlier commits ({first_count})" in post["body"]
    assert second.models["chunked"]


def test_review_local_dry_run_works_with_chunks(db_session) -> None:
    """post=False (review-local, the eval harness) stores one review, posts nothing."""
    from ido.review.pipeline import run_pipeline

    pr, repo = _seed(db_session)
    from ido.db.models import ReviewJob

    job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=SHA_A)
    db_session.add(job)
    db_session.commit()
    gh = FakeGitHubClient(pull=_pull(SHA_A), files=BIG_PR)
    result = run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM(selector=_selector),
        github=gh,
        post=False,
        repo_config=RepoConfig(),
    )
    assert not [c for c in gh.calls if c["op"] == "post_review"]
    review = db_session.get(Review, result.review_id)
    assert review.models["chunked"] and "Large PR" in review.summary


def test_offline_bench_planted_bugs_in_a_200_file_30k_line_pr(db_session, monkeypatch) -> None:
    """Offline bench case (simulated reviewer, default limits): two planted
    bugs in security-sensitive files buried among 198 filler files. Before
    chunking the AI found neither (static only); now both are reviewed first
    and posted, and the summary names what was left to static analysis."""
    import time

    for key in ("IDO_FULL_REVIEW_MAX_FILES", "IDO_CHUNK_FILES", "IDO_CHUNK_LINES"):
        monkeypatch.delenv(key)
    from ido.core.config import get_settings

    get_settings.cache_clear()
    files = [_filler(f"pkg{i % 20}/mod{i}.py", 150) for i in range(198)]
    files.insert(137, _patch("src/auth/login.py", LOGIN))
    files.insert(61, _patch("src/api/views.py", VIEWS))
    llm = FakeLLM(selector=_selector)
    pr, repo = _seed(db_session)
    start = time.perf_counter()
    _, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=files, llm=llm)
    elapsed = time.perf_counter() - start
    post = _post(gh)
    found = {(c["path"], c["line"]) for c in post["comments"]}
    assert found == {("src/auth/login.py", 2), ("src/api/views.py", 3)}
    chunks = review.models["chunked"]["chunks"]
    assert len(chunks) <= 8 and sum(c["lines"] for c in chunks) <= 5000
    assert chunks[0]["files"][0] == "src/auth/login.py"  # riskiest first
    assert "over the chunked-review limits" in post["body"]
    assert elapsed < 60, elapsed

    # the same PR with chunking off: no AI review at all (the old behaviour)
    monkeypatch.setenv("IDO_CHUNKED_REVIEW", "false")
    get_settings.cache_clear()
    pr2, repo2 = pr, repo
    _, gh2, _, _ = _run(db_session, pr2, repo2, sha=SHA_B, files=files, llm=FakeLLM([]))
    assert "over the full-review limit" in _post(gh2)["body"]
