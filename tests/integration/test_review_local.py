"""`ido review-local`: full pipeline from a real local git repo, no network."""

from __future__ import annotations

import subprocess

import pytest

from ido.llm.client import FakeLLM

LLM_RESPONSE = {
    "findings": [
        {
            "file_path": "src/example.py",
            "line_start": 1,
            "line_end": 2,
            "category": "correctness",
            "severity": "medium",
            "title": "Division by zero when n is 0",
            "description": "average() divides by n without a zero check.",
            "evidence": ["return total / n"],
            "suggested_fix": "Guard n == 0 before dividing.",
            "confidence": 0.85,
        }
    ],
    "injection_flag": False,
    "summary": "One correctness issue found.",
}


def _git(repo, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def toy_repo(tmp_path):
    repo = tmp_path / "toy"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("# toy\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    src = repo / "src"
    src.mkdir()
    (src / "example.py").write_text("def average(total, n):\n    return total / n\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add average")
    return repo


class TestReviewLocal:
    def test_offline_review_reports_findings(self, toy_repo) -> None:
        from ido.review.local import run_local_review

        review_id, report = run_local_review(
            repo_path=str(toy_repo),
            base="main",
            head="feature",
            llm_client=FakeLLM([LLM_RESPONSE]),
        )
        assert review_id >= 1
        assert "Ido local review" in report
        assert "Division by zero" in report
        assert "src/example.py:1-2" in report
        assert "passed: 1" in report
        assert (toy_repo / ".ido" / "local.db").is_file()

        # audit trail exists even in local mode
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import sessionmaker

        from ido.db.models import AuditEvent

        engine = create_engine(f"sqlite:///{toy_repo / '.ido' / 'local.db'}")
        session = sessionmaker(bind=engine)()
        try:
            actions = list(session.scalars(select(AuditEvent.action)))
            assert "pr_fetched" in actions
            assert "review_produced" in actions
            assert "gate_completed" in actions
            assert "review_stored" in actions
            assert "review_posted" not in actions  # local mode never posts
        finally:
            session.close()

    def test_split_diff_parses_git_output(self, toy_repo) -> None:
        from ido.review.local import split_diff

        out = subprocess.run(
            ["git", "-C", str(toy_repo), "diff", "--no-color", "main...feature"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        files = split_diff(out)
        assert len(files) == 1
        assert files[0]["filename"] == "src/example.py"
        assert files[0]["status"] == "added"
        assert "@@" in files[0]["patch"]

    def test_empty_diff_still_runs(self, toy_repo) -> None:
        from ido.review.local import run_local_review

        _git(toy_repo, "checkout", "main")
        review_id, report = run_local_review(
            repo_path=str(toy_repo),
            base="main",
            head="main",
            llm_client=FakeLLM([{"findings": [], "summary": "Clean."}]),
        )
        assert "Ido found nothing worth your time" in report
