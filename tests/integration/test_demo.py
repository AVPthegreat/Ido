"""Offline demo: canned per-stage answers on the shipped diff, single and multi.

Also covers the `review-local` second-run crash (installation 0 inserted
twice) and that the multi pipeline is the production default.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from ido.core.config import Settings, get_settings
from ido.db.models import Finding, GateCheck
from ido.demo import HALLUCINATED, demo_llm, make_demo_repo
from tests.static_support import semgrep_bin

# With Semgrep installed the static stage finds the SQL injection, the shell
# injection and the hard-coded key; the matching agent findings fold into those
# static findings (stored as merged, not posted twice), so 3 more rows are
# "rejected". Without Semgrep the review is the agents' alone.
HAS_SEMGREP = semgrep_bin() is not None
COUNTS = "passed: 5, rejected: 5" if HAS_SEMGREP else "passed: 5, rejected: 2"


@pytest.fixture
def demo_repo(tmp_path):
    return make_demo_repo(tmp_path / "payments-demo")


def _set_pipeline(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("IDO_PIPELINE", name)
    get_settings.cache_clear()


def _findings(repo) -> list[Finding]:
    engine = create_engine(f"sqlite:///{repo / '.ido' / 'local.db'}")
    session = sessionmaker(bind=engine)()
    try:
        return list(session.scalars(select(Finding).order_by(Finding.id)))
    finally:
        session.close()


@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_demo_runs_offline(demo_repo, monkeypatch: pytest.MonkeyPatch, pipeline: str) -> None:
    from ido.review.local import run_local_review

    _set_pipeline(monkeypatch, pipeline)
    review_id, report = run_local_review(
        repo_path=str(demo_repo), base="main", head="feature", llm_client=demo_llm()
    )
    assert review_id >= 1
    assert f"pipeline: {pipeline}" in report
    assert COUNTS in report
    assert "SQL injection in find_invoices" in report
    if HAS_SEMGREP:
        assert "Found by Semgrep (`ido.python.sql-injection.string-built-query`, CWE-89)" in report
    findings = {f.title: f for f in _findings(demo_repo)}
    ghost = findings[HALLUCINATED["title"]]
    assert ghost.gate_status == "rejected"
    assert ghost.gate_reason["rejection"].startswith("hallucinated evidence")
    if pipeline == "multi":
        assert "Verifier (G2): **PLAUSIBLE**" in report


def test_review_local_twice_reuses_rows(demo_repo, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.review.local import run_local_review

    _set_pipeline(monkeypatch, "multi")
    first, _ = run_local_review(
        repo_path=str(demo_repo), base="main", head="feature", llm_client=demo_llm()
    )
    second, report = run_local_review(
        repo_path=str(demo_repo), base="main", head="feature", llm_client=demo_llm()
    )
    assert second == first + 1
    assert "passed: 5" in report


def test_demo_hallucination_check_rows(demo_repo, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.review.local import run_local_review

    _set_pipeline(monkeypatch, "multi")
    run_local_review(repo_path=str(demo_repo), base="main", head="feature", llm_client=demo_llm())
    engine = create_engine(f"sqlite:///{demo_repo / '.ido' / 'local.db'}")
    session = sessionmaker(bind=engine)()
    try:
        failed = list(
            session.scalars(
                select(GateCheck).where(
                    GateCheck.check_name == "evidence_in_hunk", GateCheck.result == "fail"
                )
            )
        )
        assert len(failed) == 1
        assert failed[0].detail["missing"] == ["return total / len(amounts)"]
    finally:
        session.close()


def test_cli_demo_command(capsys, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from ido import cli

    monkeypatch.setattr(
        "sys.argv", ["ido", "demo", "--pipeline", "multi", "--dir", str(tmp_path / "d")]
    )
    cli.main()
    out = capsys.readouterr().out
    assert "OFFLINE DEMO (multi pipeline)" in out
    assert COUNTS in out


def test_multi_is_the_default_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IDO_PIPELINE", raising=False)
    assert Settings().pipeline == "multi"
