"""Phase 5 end-to-end: /ido fix -> preview -> /ido approve -> fix PR.

Covers the DoD explicitly:
  - find -> /ido fix -> preview -> /ido approve -> fix PR targeting the
    feature branch
  - head-push mid-flow invalidates the preview (regenerates)
  - unprivileged user's /ido fix is refused + audited
  - Ido NEVER writes to the PR branch (only ido/fix/* refs are created)
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    Finding,
    FixRequest,
    FixStatus,
)
from ido.fixes.commands import IdoCommand
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, _seed
from tests.integration.test_pipeline_flow import PULL as _BASE_PULL

# the live PR as GitHub returns it: head and base in the same repository
PULL = {
    **_BASE_PULL,
    "head": {**_BASE_PULL["head"], "repo": {"full_name": "org/repo"}},
    "base": {**_BASE_PULL["base"], "repo": {"full_name": "org/repo"}},
}

FILE_AT_HEAD = (
    "MAX_RETRIES = 3\n"
    "\n"
    "def run(task):\n"
    "    for i in range(0, MAX_RETRIES + 1):\n"
    "        try:\n"
    "            return task()\n"
    "        except Exception:\n"
    "            continue\n"
)

GOOD_PREVIEW_PATCH = (
    "--- a/src/retry.py\n"
    "+++ b/src/retry.py\n"
    "@@ -4,1 +4,1 @@\n"
    "-    for i in range(0, MAX_RETRIES + 1):\n"
    "+    for i in range(0, MAX_RETRIES):\n"
)

PATCH_LLM = {
    "patch": GOOD_PREVIEW_PATCH,
}


@pytest.fixture(autouse=True)
def fake_fix_enqueue(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    enqueued: list[str] = []
    monkeypatch.setattr(
        "ido.fixes.service.enqueue_fix_request", lambda fix_id: enqueued.append(fix_id)
    )
    monkeypatch.setattr(
        "ido.fixes.service.enqueue_review_job", lambda job_id: enqueued.append(job_id)
    )
    return enqueued


@pytest.fixture
def review_seeded(db_session):
    """Pipeline run once so a passed finding exists; returns (job, pr, repo, finding)."""
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([LLM_RESPONSE]),
        github=FakeGitHubClient(pull=PULL, files=FILES),
    )
    db_session.expire_all()
    finding = db_session.scalar(select(Finding).where(Finding.gate_status == "passed"))
    pr.author_login = "test-author"
    pr.head_ref = PULL["head"]["ref"]
    db_session.commit()
    return job, pr, repo, finding


def _fake_gh() -> FakeGitHubClient:
    gh = FakeGitHubClient(
        pull=PULL,
        files=FILES,
        file_contents={f"src/retry.py@{PULL['head']['sha']}": FILE_AT_HEAD},
    )
    gh._permissions["writer-user"] = "write"  # noqa: SLF001 - test scripting
    # the PR author is a repository writer here; outsiders are tested separately
    gh._permissions["test-author"] = "write"  # noqa: SLF001 - test scripting
    return gh


def _run_worker(db_session, monkeypatch: pytest.MonkeyPatch, fix_id: str, gh) -> None:
    from ido.fixes.worker import run_fix_request

    monkeypatch.setattr("ido.fixes.worker.build_fix_github_client", lambda session, repository: gh)
    monkeypatch.setattr("ido.fixes.worker.build_fix_llm", lambda: FakeLLM([PATCH_LLM]))
    run_fix_request(fix_id)


class TestFixFlow:
    def test_full_flow_fix_preview_approve_pr(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()

        # author requests the fix (no permission check needed for the author)
        from ido.fixes.service import handle_fix_command

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        assert outcome["status"] == "enqueued"
        fix = db_session.scalar(select(FixRequest))
        assert fix.status == FixStatus.preview_pending.value

        # worker generates + validates the preview, posts it, arms the TTL
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.awaiting_approval.value
        assert fix.preview_diff == GOOD_PREVIEW_PATCH
        assert fix.base_sha == PULL["head"]["sha"]
        assert fix.expires_at is not None
        assert any(c["check"] == "git_apply_check" for c in fix.validation["checks"])
        # the preview names what was and was not checked, and says it is a suggestion
        preview = next(c for c in gh.calls if c["op"] == "post_issue_comment")
        assert "Checks passed:" in preview["body"]
        assert "suggested fix" in preview["body"]

        # approve by a writer
        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="approve", target=fix.external_key),
            repository=repo,
            pr=pr,
            commenter="writer-user",
        )
        db_session.expire_all()
        assert outcome["status"] == "applied"
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.applied.value
        assert fix.fix_pr_number == 99
        assert fix.branch.startswith("ido/fix/")

        # the fix PR targets the feature branch, not main
        create_pr = next(c for c in gh.calls if c["op"] == "create_pull")
        assert create_pr["base"] == PULL["head"]["ref"]
        assert create_pr["head"].startswith("ido/fix/")

        # GUARDRAIL: the only ref created is ido/fix/*; no write to the PR branch
        refs = [c for c in gh.calls if c["op"] == "create_ref"]
        assert len(refs) == 1
        assert refs[0]["ref"].startswith("refs/heads/ido/fix/")
        branch_writes = [c for c in gh.calls if c["op"] in ("update_ref", "delete_ref", "merge")]
        assert branch_writes == []
        # the commit's parent is the PR head (stacked), tree touches one file
        commit = next(c for c in gh.calls if c["op"] == "create_commit")
        assert commit["parents"] == [PULL["head"]["sha"]]
        tree = next(c for c in gh.calls if c["op"] == "create_tree")
        assert tree["entries"][0]["path"] == "src/retry.py"

        # audit chain for the whole flow
        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        for expected in ("fix_requested", "fix_enqueued", "fix_preview_ready", "fix_applied"):
            assert expected in actions

    def test_preview_title_with_a_fence_stays_inert(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A multi-line title must not put a fence mid-line in the preview comment."""
        from ido.fixes.service import handle_fix_command

        _, pr, repo, finding = review_seeded
        finding.title = "Bug\n```\n<img src=x> @victim owner/repo#3\n```"
        db_session.commit()
        gh = _fake_gh()
        handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        _run_worker(db_session, monkeypatch, db_session.scalar(select(FixRequest)).id, gh)
        body = next(c for c in gh.calls if c["op"] == "post_issue_comment")["body"]
        from markdown_it import MarkdownIt

        from tests.unit.test_render_properties import assert_safe

        head = body.split("\n", 1)[0]
        assert head.startswith("**Ido fix preview")
        assert_safe(head, details=0, link_ok=lambda href: False)
        # the diff is still one fenced block, not swallowed by a fence the title opened
        fences = [t for t in MarkdownIt("commonmark").parse(body) if t.type == "fence"]
        assert [(t.info, t.content.rstrip("\n")) for t in fences] == [
            ("diff", GOOD_PREVIEW_PATCH.rstrip("\n"))
        ]

    def test_unauthorized_user_refused_and_audited(self, db_session, review_seeded) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()  # "random-user" has no permission entry -> none
        from ido.fixes.service import handle_fix_command

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="random-user",
        )
        assert outcome["status"] == "refused"
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "fix_unauthorized" in actions
        assert "fix_unauthorized_comment" in actions
        assert db_session.scalar(select(FixRequest)) is None

    def test_head_move_invalidates_preview_and_regenerates(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        from ido.fixes.service import handle_fix_command

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.awaiting_approval.value

        # author force-pushes: head moves
        moved = {**PULL, "head": {**PULL["head"], "sha": "fff000aaa111bbb222ccc333ddd444ee"}}
        gh._pull = moved  # noqa: SLF001 - test scripting

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="approve", target=fix.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        db_session.expire_all()
        assert outcome["status"] == "regenerating"
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.preview_pending.value
        assert db_session.get(FixRequest, fix.id).fix_pr_number is None
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "fix_invalidated_head_moved" in actions
        # nothing was applied
        assert not any(c["op"] == "create_ref" for c in gh.calls)

    def test_expired_preview_rejected_at_approve(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        from datetime import UTC, datetime, timedelta

        from ido.fixes.service import handle_fix_command

        handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        fix.expires_at = datetime.now(UTC) - timedelta(days=1)
        db_session.commit()

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="approve", target=fix.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        db_session.expire_all()
        assert outcome["status"] == "expired"
        assert db_session.get(FixRequest, fix.id).status == FixStatus.expired.value

    def test_validation_failure_marks_failed_and_comments(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        bad_llm = {"patch": "--- a/other.py\n+++ b/other.py\n@@ -1,1 +1,1 @@\n-a\n+b\n"}
        from ido.fixes.worker import run_fix_request

        monkeypatch.setattr(
            "ido.fixes.worker.build_fix_github_client", lambda session, repository: gh
        )
        monkeypatch.setattr("ido.fixes.worker.build_fix_llm", lambda: FakeLLM([bad_llm]))
        from ido.fixes.service import handle_fix_command

        handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        fix = db_session.scalar(select(FixRequest))
        with pytest.raises(RuntimeError):
            run_fix_request(str(fix.id))
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.failed.value
        assert "single_file" in fix.error
        # explanatory comment posted
        assert any(c["op"] == "post_issue_comment" for c in gh.calls)

    def test_second_approval_at_same_head_gets_its_own_branch(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # the branch name is finding + head sha; a second fix of the same finding
        # at the same head used to fail create_ref with a 422 and error the approve
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        from ido.fixes.service import handle_fix_command

        branches = []
        for _ in range(2):
            handle_fix_command(
                db_session,
                gh,
                command=IdoCommand(name="fix", target=finding.external_key),
                repository=repo,
                pr=pr,
                commenter="test-author",
            )
            fix = db_session.scalar(
                select(FixRequest).where(FixRequest.status == FixStatus.preview_pending.value)
            )
            _run_worker(db_session, monkeypatch, fix.id, gh)
            db_session.expire_all()
            fix = db_session.get(FixRequest, fix.id)
            outcome = handle_fix_command(
                db_session,
                gh,
                command=IdoCommand(name="approve", target=fix.external_key),
                repository=repo,
                pr=pr,
                commenter="writer-user",
            )
            assert outcome["status"] == "applied", (outcome, fix.status, fix.error)
            branches.append(outcome["branch"])
        assert branches[0] != branches[1]
        assert branches[1].startswith(branches[0] + "-FX-")
        pulls = [c["head"] for c in gh.calls if c["op"] == "create_pull"]
        assert pulls == branches

    def test_model_declines_posts_no_fix_comment_without_crash(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # {"patch": ""} is the prompt's "no safe fix" answer; it used to fail the
        # PatchOutput schema twice and crash the job with no PR comment
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        from ido.fixes.service import handle_fix_command
        from ido.fixes.worker import run_fix_request

        monkeypatch.setattr(
            "ido.fixes.worker.build_fix_github_client", lambda session, repository: gh
        )
        monkeypatch.setattr("ido.fixes.worker.build_fix_llm", lambda: FakeLLM([{"patch": ""}]))
        handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        fix = db_session.scalar(select(FixRequest))
        run_fix_request(str(fix.id))  # no exception
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.failed.value
        assert "no fix proposed" in fix.error
        comments = [c for c in gh.calls if c["op"] == "post_issue_comment"]
        assert comments and "could not propose a fix" in comments[-1]["body"]
        assert not [c for c in gh.calls if c["op"] in ("create_ref", "create_pull")]

    def test_reject_flow(self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        from ido.fixes.service import handle_fix_command

        handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="fix", target=finding.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)

        outcome = handle_fix_command(
            db_session,
            gh,
            command=IdoCommand(name="reject", target=fix.external_key),
            repository=repo,
            pr=pr,
            commenter="test-author",
        )
        db_session.expire_all()
        assert outcome["status"] == "rejected"
        assert db_session.get(FixRequest, fix.id).status == FixStatus.rejected.value
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "fix_rejected" in actions


FORK_PULL = {
    **PULL,
    "head": {**PULL["head"], "repo": {"full_name": "outsider/repo"}},
}


def _request(db_session, gh, repo, pr, finding, commenter: str) -> dict:
    from ido.fixes.service import handle_fix_command

    return handle_fix_command(
        db_session,
        gh,
        command=IdoCommand(name="fix", target=finding.external_key),
        repository=repo,
        pr=pr,
        commenter=commenter,
    )


def _decide(db_session, gh, repo, pr, name: str, fix_key: str, commenter: str) -> dict:
    from ido.fixes.service import handle_fix_command

    return handle_fix_command(
        db_session,
        gh,
        command=IdoCommand(name=name, target=fix_key),
        repository=repo,
        pr=pr,
        commenter=commenter,
    )


def _no_writes(gh: FakeGitHubClient) -> bool:
    ops = {"create_blob", "create_tree", "create_commit", "create_ref", "create_pull"}
    return not [c for c in gh.calls if c["op"] in ops]


class TestFixAuthorizationAndForks:
    """CRITICAL: an outsider's fork PR must never make Ido write to the base repo."""

    def test_non_writer_pr_author_cannot_request_a_fix(self, db_session, review_seeded) -> None:
        # the author used to be authorized just for being the author
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        del gh._permissions["test-author"]  # noqa: SLF001 - an outside contributor
        out = _request(db_session, gh, repo, pr, finding, "test-author")
        assert out == {"status": "refused", "reason": "unauthorized"}
        assert db_session.scalar(select(FixRequest)) is None
        assert _no_writes(gh)

    def test_non_writer_pr_author_cannot_approve_or_reject(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "writer-user")
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        del gh._permissions["test-author"]  # noqa: SLF001
        for name in ("approve", "reject"):
            out = _decide(db_session, gh, repo, pr, name, fix.external_key, "test-author")
            assert out == {"status": "refused", "reason": "unauthorized"}
        assert db_session.get(FixRequest, fix.id).status == FixStatus.awaiting_approval.value
        assert _no_writes(gh)

    @pytest.mark.parametrize("head_repo", [{"full_name": "outsider/repo"}, None])
    def test_fork_pr_fix_request_refused_even_for_a_writer(
        self, db_session, review_seeded, head_repo
    ) -> None:
        # a deleted fork (head.repo null) is treated as a fork: fail closed
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        gh._pull = {**PULL, "head": {**PULL["head"], "repo": head_repo}}  # noqa: SLF001
        out = _request(db_session, gh, repo, pr, finding, "writer-user")
        assert out == {"status": "refused", "reason": "fork"}
        assert db_session.scalar(select(FixRequest)) is None
        comments = [c["body"] for c in gh.calls if c["op"] == "post_issue_comment"]
        assert comments and "forks" in comments[-1]
        assert _no_writes(gh)

    def test_pr_turned_fork_at_approve_pushes_nothing(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "writer-user")
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        gh._pull = FORK_PULL  # noqa: SLF001 - head now reported in a fork
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out == {"status": "refused", "reason": "fork"}
        db_session.expire_all()
        assert db_session.get(FixRequest, fix.id).status == FixStatus.failed.value
        assert _no_writes(gh)

    def test_failed_pr_open_marks_failed_and_removes_the_orphan_branch(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.github.client import GitHubError

        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "writer-user")
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)

        def boom(*_a, **_k):
            raise GitHubError(422, "Validation Failed")

        monkeypatch.setattr(gh, "create_pull", boom)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "failed"
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)
        assert fix.status == FixStatus.failed.value
        assert "fix PR not opened" in fix.error
        created = next(c["ref"] for c in gh.calls if c["op"] == "create_ref")
        deleted = [c["ref"] for c in gh.calls if c["op"] == "delete_ref"]
        assert deleted == [created.removeprefix("refs/")]
        assert deleted[0].startswith("heads/ido/fix/")

    def test_failed_ref_create_marks_failed(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.github.client import GitHubError

        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "writer-user")
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        fix = db_session.get(FixRequest, fix.id)

        def boom(*_a, **_k):
            raise GitHubError(403, "Resource not accessible by integration")

        monkeypatch.setattr(gh, "create_ref", boom)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "failed"
        db_session.expire_all()
        assert db_session.get(FixRequest, fix.id).status == FixStatus.failed.value
        assert not [c for c in gh.calls if c["op"] == "create_pull"]


def _other_pr(db_session, repo, *, same_repo: bool):
    """A PR somewhere else: another repository (e.g. the attacker's fork) or another PR."""
    from ido.db.models import PullRequest, Repository

    if same_repo:
        target_repo = repo
        number = 8
    else:
        target_repo = Repository(
            github_repo_id=99, installation_id=repo.installation_id, full_name="evil/fork"
        )
        db_session.add(target_repo)
        db_session.flush()
        number = 7
    other = PullRequest(
        repository_id=target_repo.id,
        number=number,
        head_sha=PULL["head"]["sha"],
        head_ref="feature/x",
        author_login="evil",
    )
    db_session.add(other)
    db_session.commit()
    return target_repo, other


class TestFixKeyScope:
    """FX keys are public in comments: they must only work on their own PR."""

    def _preview(self, db_session, gh, repo, pr, finding, monkeypatch) -> FixRequest:
        _request(db_session, gh, repo, pr, finding, "writer-user")
        fix = db_session.scalar(select(FixRequest))
        _run_worker(db_session, monkeypatch, fix.id, gh)
        db_session.expire_all()
        return db_session.get(FixRequest, fix.id)

    @pytest.mark.parametrize("same_repo", [False, True])
    @pytest.mark.parametrize("name", ["approve", "reject"])
    def test_key_from_another_pr_or_repo_changes_nothing(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch, name, same_repo
    ) -> None:
        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        fix = self._preview(db_session, gh, repo, pr, finding, monkeypatch)
        other_repo, other_pr = _other_pr(db_session, repo, same_repo=same_repo)
        gh._permissions["evil"] = "admin"  # noqa: SLF001 - writer on their own repo
        before = len(gh.calls)
        out = _decide(db_session, gh, other_repo, other_pr, name, fix.external_key, "evil")
        assert out["status"] == "ignored"
        assert "no such fix" in out["reason"]
        db_session.expire_all()
        assert db_session.get(FixRequest, fix.id).status == FixStatus.awaiting_approval.value
        assert gh.calls[before:] == []  # no API call at all, let alone a write

    def test_transient_github_error_at_approve_is_retryable(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.github.client import GitHubError

        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        fix = self._preview(db_session, gh, repo, pr, finding, monkeypatch)
        real_get_pull = gh.get_pull

        def flaky(*_a, **_k):
            raise GitHubError(502, "Bad Gateway")

        monkeypatch.setattr(gh, "get_pull", flaky)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "retry"
        db_session.expire_all()
        assert db_session.get(FixRequest, fix.id).status == FixStatus.awaiting_approval.value
        assert _no_writes(gh)

        monkeypatch.setattr(gh, "get_pull", real_get_pull)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "applied"

    def test_transient_error_opening_the_pr_is_retryable_and_cleans_up(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.github.client import GitHubError

        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        fix = self._preview(db_session, gh, repo, pr, finding, monkeypatch)
        real_create_pull = gh.create_pull

        def flaky(*_a, **_k):
            raise GitHubError(503, "Service Unavailable")

        monkeypatch.setattr(gh, "create_pull", flaky)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "retry"
        assert [c for c in gh.calls if c["op"] == "delete_ref"]
        monkeypatch.setattr(gh, "create_pull", real_create_pull)
        out = _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")
        assert out["status"] == "applied"


class TestFixTextFromTheModel:
    """Review #43 round 4: model-written text in commit messages and failure comments."""

    def test_commit_message_and_pr_cannot_close_or_reference_issues(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.fixes import push
        from ido.github.render_guard import CLOSING_REF, check

        _, pr, repo, finding = review_seeded
        finding.title = (
            "Fixes #12, closes owner/other#3, RESOLVED: GH-4, fix https://github.com/o/r/issues/5"
        )
        db_session.commit()
        built: list[str] = []
        real = push.push_patch_branch

        def spy(*args, **kwargs):
            built.append(kwargs["message"])
            return real(*args, **kwargs)

        monkeypatch.setattr(push, "push_patch_branch", spy)
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "test-author")
        _run_worker(db_session, monkeypatch, db_session.scalar(select(FixRequest)).id, gh)
        db_session.expire_all()
        fix = db_session.scalar(select(FixRequest))
        assert (
            _decide(db_session, gh, repo, pr, "approve", fix.external_key, "writer-user")["status"]
            == "applied"
        )

        commit = next(c for c in gh.calls if c["op"] == "create_commit")
        create_pr = next(c for c in gh.calls if c["op"] == "create_pull")
        # what the service builds is already safe, before the client's own guard
        for text in (built[0], commit["message"], create_pr["title"], create_pr["body"]):
            assert CLOSING_REF.search(text) is None, text
        for text in (built[0], commit["message"]):
            assert "@" not in text, text  # the requester as plain text: no ping
            assert all(check(line) == [] for line in text.split("\n")), text
        assert "Requested by test-author" in built[0]

    def test_validation_failure_reason_is_sanitized(
        self, db_session, review_seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Probe p8: the failure reason quotes paths from the model's patch."""
        from ido.fixes.worker import run_fix_request
        from ido.github.render_guard import PLAIN_NOTE, check

        _, pr, repo, finding = review_seeded
        gh = _fake_gh()
        _request(db_session, gh, repo, pr, finding, "test-author")
        bad = GOOD_PREVIEW_PATCH.replace("src/retry.py", "x_www.evil.com/a@-evil.com", 1)
        monkeypatch.setattr(
            "ido.fixes.worker.build_fix_github_client", lambda session, repository: gh
        )
        monkeypatch.setattr("ido.fixes.worker.build_fix_llm", lambda: FakeLLM([{"patch": bad}]))
        with pytest.raises(RuntimeError, match="validation failed"):
            run_fix_request(db_session.scalar(select(FixRequest)).id)
        body = next(c for c in gh.calls if c["op"] == "post_issue_comment")["body"]
        assert "failed validation" in body
        assert not body.startswith(PLAIN_NOTE)  # sanitized, not the guard's fallback
        assert check(body) == []
