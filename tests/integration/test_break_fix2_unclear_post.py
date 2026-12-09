"""Break fix2: an UNCLEAR post outcome never leads to a second review on GitHub.

Review of PR #47 (R1): a read timeout, a 5xx after the write, a job timeout in the
middle of the request or a killed worker released the pre-post claim, and the RQ
retry posted again. Now only an error that proves nothing was created (a 4xx, a
connection that never opened) frees the head; otherwise the claim is kept and
every reclaim first lists the PR's reviews and adopts the one that landed.
"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from rq.timeouts import JobTimeoutException

from ido.db.models import AuditEvent, Review, utcnow_naive
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.review.post_claim import find_posted_review, post_failed_cleanly
from tests.integration.test_break_reliability import FILES, PULL, SHA, _job
from tests.integration.test_break_review_fixes import _posts, _same_head_job, _wire_fake

PIPELINES = pytest.mark.parametrize("pipeline", ["single", "multi"])


def _use(monkeypatch, pipeline: str) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    get_settings.cache_clear()


def _statuses(db_session) -> list[str]:
    db_session.expire_all()
    return [r.status for r in db_session.query(Review).order_by(Review.id).all()]


def _actions(db_session, action: str) -> int:
    return db_session.query(AuditEvent).filter_by(action=action).count()


# -- classification -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "clean"),
    [
        (GitHubError(422, "stale position"), True),
        (GitHubError(403, "secondary rate limit"), True),
        (GitHubError(429, "too many"), True),
        (GitHubError(404, "gone"), True),
        (GitHubError(408, "request timeout"), False),
        (GitHubError(500, "boom"), False),
        (GitHubError(502, "bad gateway"), False),
        (httpx.ConnectError("refused"), True),
        (httpx.ConnectTimeout("no connect"), True),
        (httpx.ReadTimeout("no answer"), False),
        (httpx.RemoteProtocolError("dropped"), False),
        (JobTimeoutException("rq timeout"), False),
        (KeyboardInterrupt(), False),
        (RuntimeError("anything else"), False),
    ],
)
def test_only_proof_of_no_write_counts_as_clean(exc: BaseException, clean: bool) -> None:
    assert post_failed_cleanly(exc) is clean


# -- the HTTP layer never resends a review on a 5xx ----------------------------------


def _client(handler) -> GitHubClient:
    return GitHubClient(pat_token="t", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_post_review_is_not_resent_on_a_5xx(monkeypatch) -> None:
    monkeypatch.setattr("time.sleep", lambda *_: None)
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(502, json={"message": "bad gateway"})

    with pytest.raises(GitHubError) as info:
        _client(handler).post_review("o/r", 7, body="s", comments=[], commit_id="abc")
    assert info.value.status == 502
    assert len(sent) == 1  # GitHub may have created it: no blind resend
    assert sent[0]["commit_id"] == "abc"


def test_post_review_still_waits_out_a_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr("time.sleep", lambda *_: None)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={})
        return httpx.Response(200, json={"id": 9})

    assert _client(handler).post_review("o/r", 7, body="s", comments=[])["id"] == 9
    assert calls["n"] == 2


def test_reads_still_retry_a_5xx(monkeypatch) -> None:
    monkeypatch.setattr("time.sleep", lambda *_: None)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(502, json={})
        return httpx.Response(200, json=[{"id": 1}])

    assert _client(handler).list_reviews("o/r", 7) == [{"id": 1}]
    assert calls["n"] == 2


def test_find_posted_review_matches_head_and_exact_body() -> None:
    gh = FakeGitHubClient(pull=PULL)
    gh.reviews = [
        {"id": 1, "body": "S", "commit_id": "other-head"},  # an older push
        {"id": 2, "body": "someone else's review", "commit_id": SHA},
        {"id": 3, "body": "S\r\n", "commit_id": SHA},
    ]
    kw = {"repo_full_name": "o/r", "pr_number": 1, "head_sha": SHA}
    assert find_posted_review(gh, summary="S", **kw) == 3
    assert find_posted_review(gh, summary="T", **kw) is None
    assert find_posted_review(gh, summary=None, **kw) is None


# -- retries after an unclear post ----------------------------------------------------


@PIPELINES
def test_a_4xx_releases_the_claim_and_the_retry_posts_once(
    db_session, monkeypatch, pipeline
) -> None:
    from ido.review.jobs import run_review_job

    _use(monkeypatch, pipeline)
    job = _job(db_session)
    gh = FakeGitHubClient(
        pull=PULL,
        files=FILES,
        post_review_errors=[GitHubError(403, "secondary rate limit")],
    )
    _wire_fake(monkeypatch, gh)
    with pytest.raises(GitHubError):
        run_review_job(str(job.id))
    assert _statuses(db_session) == ["failed"]  # refused: nothing on GitHub, head free
    run_review_job(str(job.id))  # the RQ retry
    assert len(gh.reviews) == 1
    assert _statuses(db_session) == ["failed", "posted"]


@PIPELINES
@pytest.mark.parametrize(
    "landed_error",
    [httpx.ReadTimeout("no answer"), GitHubError(502, "bad gateway"), JobTimeoutException("t")],
    ids=["read-timeout", "5xx-after-write", "job-timeout"],
)
def test_an_unclear_post_that_landed_is_adopted_not_reposted(
    db_session, monkeypatch, pipeline, landed_error
) -> None:
    from ido.review.jobs import run_review_job

    _use(monkeypatch, pipeline)
    job = _job(db_session)
    gh = FakeGitHubClient(pull=PULL, files=FILES, post_review_landed_errors=[landed_error])
    _wire_fake(monkeypatch, gh)
    with pytest.raises(type(landed_error)):
        run_review_job(str(job.id))
    assert len(gh.reviews) == 1  # it DID land
    assert _statuses(db_session) == ["posting"]  # the claim is kept
    assert _actions(db_session, "post_outcome_unknown") == 1

    run_review_job(str(job.id))  # the RQ retry

    assert len(_posts(gh)) == 1 and len(gh.reviews) == 1  # no second review
    assert _statuses(db_session) == ["posted", "skipped"]
    first = db_session.query(Review).order_by(Review.id).first()
    assert first.comment_id == gh.reviews[0]["id"]
    assert _actions(db_session, "post_claim_adopted") == 1


@PIPELINES
def test_an_unclear_post_that_did_not_land_is_posted_by_the_retry(
    db_session, monkeypatch, pipeline
) -> None:
    from ido.review.jobs import run_review_job

    _use(monkeypatch, pipeline)
    job = _job(db_session)
    gh = FakeGitHubClient(
        pull=PULL, files=FILES, post_review_errors=[GitHubError(502, "bad gateway")]
    )
    _wire_fake(monkeypatch, gh)
    with pytest.raises(GitHubError):
        run_review_job(str(job.id))
    assert _statuses(db_session) == ["posting"]
    run_review_job(str(job.id))
    assert len(gh.reviews) == 1
    assert _statuses(db_session) == ["failed", "posted"]
    assert _actions(db_session, "post_claim_reclaimed") == 1
    assert any(c["op"] == "list_reviews" for c in gh.calls)  # it looked before posting


# -- a stale claim of a killed worker ------------------------------------------------


def _crashed_claim(db_session, pr_id: int, summary: str) -> Review:
    dead = _same_head_job(db_session, pr_id, "webhook")
    row = Review(
        review_job_id=dead.id,
        pull_request_id=pr_id,
        commit_sha=SHA,
        status="posting",
        summary=summary,
        claimed_at=utcnow_naive() - timedelta(hours=2),
    )
    db_session.add(row)
    db_session.commit()
    return row


@PIPELINES
def test_a_killed_workers_review_that_landed_is_adopted(db_session, monkeypatch, pipeline) -> None:
    from ido.review.jobs import run_review_job

    _use(monkeypatch, pipeline)
    job = _job(db_session)
    crashed = _crashed_claim(db_session, job.pull_request_id, "Ido summary of the killed worker")
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    gh.reviews = [{"id": 777, "body": "Ido summary of the killed worker", "commit_id": SHA}]
    _wire_fake(monkeypatch, gh)

    run_review_job(str(job.id))

    assert _posts(gh) == []
    db_session.expire_all()
    adopted = db_session.get(Review, crashed.id)
    assert adopted.status == "posted" and adopted.comment_id == 777


@PIPELINES
def test_a_reclaim_that_cannot_read_github_does_not_post(db_session, monkeypatch, pipeline) -> None:
    from ido.review.jobs import run_review_job

    _use(monkeypatch, pipeline)
    job = _job(db_session)
    crashed = _crashed_claim(db_session, job.pull_request_id, "S")
    gh = FakeGitHubClient(
        pull=PULL, files=FILES, list_reviews_error=GitHubError(503, "unavailable")
    )
    _wire_fake(monkeypatch, gh)

    with pytest.raises(GitHubError):
        run_review_job(str(job.id))  # fails; RQ retries later

    assert _posts(gh) == []
    db_session.expire_all()
    assert db_session.get(Review, crashed.id).status == "posting"  # still held
