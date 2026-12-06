"""Proofs never slow the review (fix 6, 6 Dec 2026).

The review comment is posted first; the proofs run after it as their own
queued job (ido.proof.jobs), within a time budget, and edit the posted
comment when they finish. The head tree is indexed once per review however
many findings are proved. A timeout, an error or a GitHub problem leaves the
finding exactly as posted.

The sandbox is replaced by a scripted run_test here (these tests are about
scheduling, budgets and comments, not isolation: see test_proof_stage.py).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from ido.core.config import Settings
from ido.db.models import (
    AuditEvent,
    Finding,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.llm.schema import FindingDraft
from ido.proof import jobs
from ido.proof.runners import RunRecord, Verdict
from ido.proof.sandbox import SandboxResult
from ido.proof.stage import HeadIndexCache, run_proof_stage
from ido.proof.vet import RepoIndex
from ido.repo_config import RepoConfig
from ido.review.poster import (
    PROOF_MARKER,
    format_inline_comment,
    inline_comment_ids,
    proof_result_section,
    proofs_pending_line,
    with_proof_result,
)
from ido.verify.gate import GatedFinding

HEAD = "c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00"
BASE = "ba5eba5eba5eba5eba5eba5eba5eba5eba5eba5e"
NAMES = ("alpha", "beta", "gamma", "delta")
SOURCE = "".join(f"def {n}(x):\n    return x + {i + 2}\n\n" for i, n in enumerate(NAMES))
TEST = "from calc import alpha\n\n\ndef test_alpha():\n    assert alpha(1) == 2\n"


def _settings(**kw: object) -> Settings:
    base: dict = {"proof_enabled": True, "proof_timeout_seconds": 30.0, "proof_max_attempts": 5}
    base.update(kw)
    return Settings(**base)


def _gated(i: int) -> GatedFinding:
    return GatedFinding(
        draft=FindingDraft(
            file_path="src/calc.py",
            line_start=3 * i + 2,
            line_end=3 * i + 2,
            category="correctness",
            severity="high",
            title=f"{NAMES[i]} adds {i + 2} instead of 1",
            description=f"{NAMES[i]}(x) must return x + 1.",
            evidence=[f"    return x + {i + 2}"],
            confidence=0.9,
        ),
        external_key=f"F-TEST{i}",
        gate_status="passed",
    )


def _github(extra_files: int = 0) -> FakeGitHubClient:
    contents = {f"src/calc.py@{HEAD}": SOURCE, f"README.md@{BASE}": "base\n"}
    for k in range(extra_files):
        contents[f"src/pkg/mod{k}.py@{HEAD}"] = f"def f{k}(a):\n    return a * {k}\n"
    if extra_files:
        contents[f"src/pkg/__init__.py@{HEAD}"] = ""
    return FakeGitHubClient(file_contents=contents, pull={"number": 3, "head": {"sha": HEAD}})


def _proof_llm() -> FakeLLM:
    def selector(call: dict) -> dict:
        assert "ProofAgent" in call["system"]
        return {
            "can_prove": True,
            "language": "python",
            "test_code": TEST,
            "expected_exception": "AssertionError",
            "explanation": "alpha(1) must be 2",
        }

    return FakeLLM(selector=selector)


def _scripted_sandbox(monkeypatch: pytest.MonkeyPatch, *, head: str = "proven") -> list[str]:
    """run_test: `head` on the PR head copy, passed on the base copy."""
    runs: list[str] = []

    def fake_run_test(pc, *, workdir, repo, support, language, filename, **kw):  # noqa: ANN001, ANN003, ANN202
        where = Path(repo).name
        runs.append(where)
        if where == "repo" and head == "timeout":
            res = SandboxResult(backend="jail", returncode=None, output="", timed_out=True)
            return Verdict("error", "the test timed out"), res
        status = head if where == "repo" else "passed"
        rec = RunRecord(
            test="test_alpha",
            outcome="failed" if status == "proven" else "passed",
            phase="call",
            exc_type="AssertionError" if status == "proven" else "",
        )
        res = SandboxResult(backend="jail", returncode=1 if status == "proven" else 0, output="")
        return Verdict(status, f"{status} run", [rec]), res

    monkeypatch.setattr("ido.proof.stage.run_test", fake_run_test)
    monkeypatch.setattr("ido.proof.stage.sandbox_unavailable", lambda pc: "")
    return runs


def _posted_review(session, gh: FakeGitHubClient, gated: list[GatedFinding]) -> Review:
    """A review as the pipeline leaves it: rows stored, comment posted, proof queued."""
    inst = Installation(installation_id=1, account_login="org")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/calc")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=3, head_sha=HEAD)
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, commit_sha=HEAD)
    session.add(job)
    session.flush()
    review = Review(review_job_id=job.id, pull_request_id=pr.id, commit_sha=HEAD, models={})
    session.add(review)
    session.flush()
    for g in gated:
        session.add(
            Finding(
                review_id=review.id,
                external_key=g.external_key,
                category="correctness",
                severity="high",
                file_path=g.draft.file_path,
                line_start=g.draft.line_start,
                line_end=g.draft.line_end,
                title=g.draft.title,
                description=g.draft.description,
                evidence={"quotes": g.draft.evidence},
                confidence=g.draft.confidence,
                gate_status="passed",
            )
        )
    summary = "## Ido review\n\n" + proofs_pending_line(len(gated))
    resp = gh.post_review(
        "org/calc",
        3,
        body=summary,
        comments=[
            {
                "path": g.draft.file_path,
                "line": g.draft.line_start,
                "body": format_inline_comment(g),
            }
            for g in gated
        ],
    )
    review.comment_id = resp["id"]
    review.summary = summary
    review.status = "posted"
    session.commit()
    jobs.schedule_proofs(
        session,
        review=review,
        job_id=job.id,
        findings=gated,
        cfg=RepoConfig(proof=True),
        settings=_settings(),
        head_sha=HEAD,
        base_sha=BASE,
    )
    return review


def _bodies(gh: FakeGitHubClient) -> list[str]:
    return [c["body"] for cs in gh.review_comments.values() for c in cs]


def _actions(session) -> list[str]:
    return [e.action for e in session.scalars(select(AuditEvent))]


class TestIndexBuiltOncePerReview:
    def test_n_findings_one_index_and_one_tree_scan(self, db_session, monkeypatch) -> None:
        _scripted_sandbox(monkeypatch)
        builds: list[Path] = []
        scans: list[int] = []
        real_from_root = RepoIndex.from_root.__func__  # type: ignore[attr-defined]
        real_sources = RepoIndex._py_sources

        def counting_from_root(cls, root):  # noqa: ANN001, ANN202
            builds.append(root)
            return real_from_root(cls, root)

        def counting_sources(self):  # noqa: ANN001, ANN202
            scans.append(1)
            return real_sources(self)

        monkeypatch.setattr(RepoIndex, "from_root", classmethod(counting_from_root))
        monkeypatch.setattr(RepoIndex, "_py_sources", counting_sources)
        gated = [_gated(i) for i in range(4)]
        gh = _github(extra_files=50)
        cache = HeadIndexCache()
        meta = run_proof_stage(
            db_session,
            job_id=None,
            repo_full_name="org/calc",
            github=gh,
            head_sha=HEAD,
            base_sha=BASE,
            findings=gated,
            rows={},
            client=_proof_llm(),
            cfg=RepoConfig(proof=True),
            settings=_settings(),
            indexes=cache,
        )
        assert meta["attempted"] == 4 and meta["proven"] == 4
        assert len(builds) == 1 and len(scans) == 1
        assert meta["index_builds"] == 1 == cache.builds
        # the test's `from calc import alpha` resolved against the indexed tree
        assert all(g.proof.get("shareable") is True for g in gated)

    def test_the_index_is_cached_by_head_sha(self, tmp_path: Path) -> None:
        cache = HeadIndexCache()
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        one = cache.get(HEAD, tmp_path)
        assert cache.get(HEAD, tmp_path) is one
        assert cache.get(BASE, tmp_path) is not one
        one.index()
        one.index()
        assert one.builds == 1
        assert one.blockers() == []

    def test_the_index_ignores_proof_tests_written_after_it(self, tmp_path: Path) -> None:
        """Built before any test is written: a later proof file does not taint it."""
        (tmp_path / "calc.py").write_text("def alpha(x):\n    return x\n", encoding="utf-8")
        head = HeadIndexCache().get(HEAD, tmp_path)
        index = head.index()
        (tmp_path / "test_ido_proof_x.py").write_text(
            "import calc\ncalc.alpha = None\n", encoding="utf-8"
        )
        assert not head.index().patched("calc.alpha")
        assert head.index() is index


class TestDeferredJob:
    def test_held_job_then_release_edits_each_comment(self, db_session, monkeypatch, proof_queue):
        runs = _scripted_sandbox(monkeypatch)
        gated = [_gated(0), _gated(1)]
        gh = _github()
        review = _posted_review(db_session, gh, gated)
        assert proof_queue == [str(review.id)]
        before = _bodies(gh)
        assert runs == [] and not any("PROVEN" in b for b in before)

        meta = jobs.run_proof_job_with(
            db_session,
            review_id=proof_queue[0],
            github=gh,
            client=_proof_llm(),
            settings=_settings(),
        )
        assert meta["state"] == "done" and meta["proven"] == 2 and meta["comments_edited"] == 2
        after = _bodies(gh)
        for old, new in zip(before, after, strict=True):
            assert "✅ PROVEN" in new and PROOF_MARKER in new
            assert old.split("\n", 1)[1] in new  # the posted comment is kept, proof added
        assert _actions(db_session).count("proof_comment_updated") == 2

    def test_budget_runs_out_finding_untouched(self, db_session, monkeypatch, proof_queue) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        llm = _proof_llm()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        before = _bodies(gh)
        # budget 300 s; the clock jumps past it after the job starts
        ticks = iter([0.0] + [10_000.0] * 50)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=_settings(),
            clock=lambda: next(ticks),
        )
        assert meta["state"] == "done" and meta["skipped"] == 0 and meta["proven"] == 0
        assert meta["budget_stopped"] == 2
        assert meta["budget_stopped_keys"] == ["F-TEST0", "F-TEST1"]
        assert _bodies(gh) == before
        assert not [c for c in gh.calls if c["op"] in ("update_review_comment", "reply_to_comment")]
        assert runs == [] and llm.calls == []
        # stopped cleanly: the remaining findings are untouched (no proof record at all)
        rows = list(db_session.scalars(select(Finding)))
        assert {r.proof_status for r in rows} == {None}
        assert all(r.gate_status == "passed" for r in rows)
        assert "0 of 2 proven. 2 not run" in gh.review_bodies[int(review.comment_id)]

    def test_sandbox_timeout_finding_untouched(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch, head="timeout")
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["error"] == 1 and meta["comments_edited"] == 0
        assert _bodies(gh) == before
        row = db_session.scalar(select(Finding))
        assert row is not None and row.proof_status == "error" and row.gate_status == "passed"

    def test_not_proven_adds_one_line(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch, head="passed")
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        (body,) = _bodies(gh)
        assert "Proof: not proven" in body and "PROVEN**" not in body

    def test_edit_fails_reply_is_added(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        gh._update_comment_errors = [GitHubError(500, "boom")]
        review = _posted_review(db_session, gh, [_gated(0)])
        before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["proven"] == 1
        replies = [c for c in gh.calls if c["op"] == "reply_to_comment"]
        assert len(replies) == 1 and "**Proof**" in replies[0]["body"]
        assert _bodies(gh) == before
        assert "proof_comment_replied" in _actions(db_session)

    def _record_ids(self, session, gh: FakeGitHubClient, review: Review, gated) -> dict:
        """What the pipeline does right after posting (PR #44 review, finding 2)."""
        posted = [(g.draft.file_path, g.draft.line_start, "", g.external_key) for g in gated]
        ids = inline_comment_ids(
            gh, repo_full_name="org/calc", pr_number=3, review_id=review.comment_id, posted=posted
        )
        for row in session.scalars(select(Finding)):
            row.inline_comment_id = ids.get(row.external_key)
        session.commit()
        return ids

    def _edits(self, session) -> dict:
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "proof_comment_updated")
        )
        return {e.entity_id: e.payload["comment_id"] for e in events}

    def test_edits_by_recorded_comment_id_not_by_footer(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        gated = [_gated(0), _gated(1)]
        review = _posted_review(db_session, gh, gated)
        listed = gh.review_comments[review.comment_id]
        ids = self._record_ids(db_session, gh, review, gated)
        assert ids == {"F-TEST0": listed[0]["id"], "F-TEST1": listed[1]["id"]}
        # swap the bodies: an editor reading footers would edit the wrong comments
        listed[0]["body"], listed[1]["body"] = listed[1]["body"], listed[0]["body"]
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert self._edits(db_session) == ids

    def test_footer_fallback_never_takes_a_comment_another_finding_owns(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        gated = [_gated(0), _gated(1)]
        review = _posted_review(db_session, gh, gated)
        listed = gh.review_comments[review.comment_id]
        ids = self._record_ids(db_session, gh, review, gated)
        # F-TEST1 has no recorded id (an older review), and the only comment
        # whose footer says F-TEST1 is the one F-TEST0 owns
        db_session.scalar(
            select(Finding).where(Finding.external_key == "F-TEST1")
        ).inline_comment_id = None
        db_session.commit()
        listed[1]["body"] = "deleted"
        listed[0]["body"] = format_inline_comment(gated[1])
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert self._edits(db_session) == {"F-TEST0": ids["F-TEST0"]}
        assert "proof_comment_missing" in _actions(db_session)

    def test_older_review_without_ids_still_matches_by_footer(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        gated = [_gated(0), _gated(1)]
        review = _posted_review(db_session, gh, gated)  # no ids recorded
        listed = gh.review_comments[review.comment_id]
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert self._edits(db_session) == {"F-TEST0": listed[0]["id"], "F-TEST1": listed[1]["id"]}

    def test_comment_not_found_nothing_posted(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        gh.review_comments.clear()  # e.g. the comment was deleted
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["proven"] == 1 and meta["comments_edited"] == 0
        assert not [c for c in gh.calls if c["op"] in ("update_review_comment", "reply_to_comment")]
        assert "proof_comment_missing" in _actions(db_session)

    def test_github_down_while_listing_finding_untouched(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])

        def down(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise GitHubError(502, "bad gateway")

        monkeypatch.setattr(gh, "list_review_comments", down)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "done" and meta["proven"] == 1
        assert "proof_comment_failed" in _actions(db_session)

    def test_switched_off_before_the_job_runs(self, db_session, monkeypatch, proof_queue) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=_proof_llm(),
            settings=_settings(proof_enabled=False),
        )
        assert meta["state"] == "cancelled" and runs == []
        assert db_session.scalar(select(Finding)).proof_status is None  # type: ignore[union-attr]

    def test_enqueue_failure_leaves_the_review_posted(self, db_session, monkeypatch) -> None:
        def broken(review_id: str) -> str:
            raise ConnectionError("redis is down")

        jobs.set_enqueuer(broken)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        assert review.status == "posted"
        assert review.models["proof"]["state"] == "enqueue_failed"
        assert "proof_job_enqueue_failed" in _actions(db_session)

    def test_rq_entrypoint_marks_a_crash_failed(self, db_session, monkeypatch, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])

        def crash(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("unexpected")

        monkeypatch.setattr("ido.proof.jobs.run_proof_job_with", crash)
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        monkeypatch.setattr(
            "ido.llm.router.build_router",
            lambda **kw: __import__("ido.llm.router", fromlist=["ModelRouter"]).ModelRouter.single(
                _proof_llm()
            ),
        )
        jobs.run_proof_job(str(review.id))
        db_session.expire_all()
        fresh = db_session.get(Review, review.id)
        assert fresh is not None and fresh.models["proof"]["state"] == "failed"
        assert fresh.status == "posted"

    def test_no_serious_finding_nothing_queued(self, db_session, proof_queue) -> None:
        low = _gated(0)
        low.draft.severity = "low"  # type: ignore[assignment]
        gh = _github()
        review = _posted_review(db_session, gh, [low])
        assert proof_queue == [] and review.models["proof"]["state"] == "done"


class TestCommentEdit:
    PROVEN = {
        "status": "proven",
        "language": "javascript",
        "head_sha": HEAD,
        "expected_exception": "AssertionError",
        "tests": [{"test": "t", "outcome": "failed", "exc_type": "AssertionError", "message": "x"}],
    }

    def test_proven_badge_and_block(self) -> None:
        body = format_inline_comment(_gated(0))
        new = with_proof_result(body, self.PROVEN)
        first = new.splitlines()[0]
        # #40's header: "🟠 **High** · ✅ PROVEN · `cat` · **title** · 90% confident"
        assert f"**{_gated(0).draft.title}**" in first and "** · ✅ PROVEN · " in first
        assert PROOF_MARKER in new and "**Proof**" in new
        assert body.split("\n", 1)[1] in new

    def test_idempotent(self) -> None:
        body = format_inline_comment(_gated(0))
        once = with_proof_result(body, self.PROVEN)
        assert with_proof_result(once, self.PROVEN) == once
        flipped = with_proof_result(once, {"status": "not_proven", "head_sha": HEAD})
        assert "✅ PROVEN" not in flipped and flipped.count(PROOF_MARKER) == 1

    @pytest.mark.parametrize("status", ["error", "skipped", "", None])
    def test_other_outcomes_change_nothing(self, status) -> None:
        assert proof_result_section({"status": status}) == ""
        assert with_proof_result("body", {"status": status}) == ""

    def test_fits_the_comment_limit(self) -> None:
        from ido.github.sanitize import MAX_COMMENT_CHARS

        new = with_proof_result("**X** — t\n" + "a" * 5000, self.PROVEN)
        assert len(new) <= MAX_COMMENT_CHARS and new.endswith(proof_result_section(self.PROVEN))
