"""Real Semgrep / CodeQL on tiny vulnerable fixture repos, and the full review
pipeline posting their findings (spec TEST-003, TEST-004, TEST-006, TR-004).

Semgrep tests need the pinned binary (CI installs it; locally set
IDO_SEMGREP_BIN). CodeQL tests are marked `codeql` (slow, ~15-40 s per
language) and skip when the CLI is absent; run them with
IDO_CODEQL_BIN=/path/to/codeql pytest -m codeql.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, GateCheck, StaticFindingRecord
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.review.diffmodel import parse_files
from ido.static_analysis.analyzer import AnalyzerConfig, StaticAnalyzer
from tests.integration.test_pipeline_flow import PULL, _seed
from tests.static_support import (
    codeql_bin,
    files_from_sources,
    fixture_pr,
    requires_codeql,
    requires_semgrep,
    secret_source,
    semgrep_bin,
)

HEAD = PULL["head"]["sha"]


def _analyze(files_data: list[dict], contents: dict[str, str], *, semgrep=True, codeql=False):
    cfg = AnalyzerConfig(
        semgrep_enabled=semgrep,
        semgrep_bin=semgrep_bin() or "semgrep",
        codeql_enabled=codeql,
        codeql_bin=codeql_bin() or "codeql",
        codeql_timeout=600,
    )
    return StaticAnalyzer(cfg).analyze(parse_files(files_data), lambda p: contents[p])


def _hits(report) -> set[tuple[str, str, int]]:
    return {(f.rule_id, f.file_path, f.line_start) for f in report.reportable}


# -- Semgrep on each fixture ------------------------------------------------------

SEMGREP_EXPECTED = {
    "py_sqli": {("ido.python.sql-injection.string-built-query", "app.py", 13)},
    "py_path_traversal": {
        ("ido.python.path-traversal.request-to-file", "files.py", 13),
        ("ido.python.xss.flask-unescaped-response", "files.py", 20),
    },
    "js_xss": {
        ("ido.js.xss.express-reflected", "server.js", 9),
        ("ido.js.sql-injection.string-built-query", "server.js", 13),
    },
    "java_sqli": {("ido.java.sql-injection.string-built-query", "UserDao.java", 15)},
    "go_path_traversal": {("ido.go.path-traversal.request-to-file", "main.go", 11)},
    "clean": set(),
    # regression (live review, 14 Nov 2026): a template literal passed to a prepared
    # statement's .run()/.get() is a bound parameter, not SQL; test files are skipped.
    # Only the two real string-built queries are reported.
    "js_sql_params": {
        ("ido.js.sql-injection.string-built-query", "src/store.ts", 9),
        ("ido.js.sql-injection.string-built-query", "src/store.ts", 12),
    },
    # library-level rules (rules/library.yml, quality v2): one hit each, safe twins silent
    "lib_patterns": {
        ("ido.js.redos.nested-quantifier", "util.js", 2),
        ("ido.js.xss.url-into-href", "util.js", 6),
        ("ido.js.prototype-pollution.for-in-copy", "util.js", 11),
        ("ido.python.redos.nested-quantifier", "unpack.py", 4),
        ("ido.python.path-traversal.archive-extractall", "unpack.py", 10),
    },
}


@requires_semgrep
class TestSemgrepFixtures:
    @pytest.mark.parametrize("name", sorted(SEMGREP_EXPECTED))
    def test_fixture(self, name: str) -> None:
        report = _analyze(*fixture_pr(name))
        (run,) = [r for r in report.runs if r.tool == "semgrep"]
        assert run.status == "ok", run.error
        assert run.version == "1.180.0"
        assert _hits(report) == SEMGREP_EXPECTED[name]
        for f in report.reportable:
            assert f.cwe and f.severity.value in ("high", "medium")

    def test_hardcoded_secrets_detected_and_redacted(self) -> None:
        report = _analyze(*files_from_sources({"cloud.py": secret_source()}))
        hits = _hits(report)
        assert ("ido.secrets.aws-access-key-id", "cloud.py", 5) in hits
        assert ("ido.secrets.llm-api-key", "cloud.py", 6) in hits
        for f in report.reportable:
            assert f.secret and f.evidence == []  # never echo the key
            assert "CWE-798" in f.cwe

    def test_unchanged_lines_are_flagged_not_reported(self) -> None:
        # The SQLi line exists in the file but the PR only changed line 14
        _, contents = fixture_pr("py_sqli")
        patch = (
            "--- a/app.py\n+++ b/app.py\n@@ -12,3 +12,3 @@\n"
            "     cur = conn.cursor()\n"
            '     cur.execute("SELECT id, email FROM users WHERE name = \'" + name + "\'")\n'
            '-    return {"rows": []}\n'
            '+    return {"rows": cur.fetchall()}\n'
        )
        files = [{"filename": "app.py", "status": "modified", "patch": patch}]
        report = _analyze(files, contents)
        assert report.reportable == []
        assert [(f.rule_id, f.line_start) for f in report.touched_only] == [
            ("ido.python.sql-injection.string-built-query", 13)
        ]


# -- the pipeline posts static findings ------------------------------------------


def _pr_with(*names: str, extra: dict[str, str] | None = None):
    files: list[dict] = []
    contents: dict[str, str] = {}
    for name in names:
        f, c = fixture_pr(name, prefix=f"{name}/")
        files += f
        contents.update(c)
    if extra:
        f, c = files_from_sources(extra)
        files += f
        contents.update(c)
    return files, contents


LLM_SQLI = {
    "file_path": "py_sqli/app.py",
    "line_start": 13,
    "line_end": 13,
    "category": "security",
    "severity": "critical",
    "title": "User input concatenated into SQL query",
    "description": "`name` comes from request.args and is concatenated into SQL: SQL injection.",
    "evidence": ['cur.execute("SELECT id, email FROM users WHERE name = \'" + name + "\'")'],
    "suggested_fix": "cur.execute('SELECT id, email FROM users WHERE name = ?', (name,))",
    "confidence": 0.9,
}
LLM_LOGIC = {
    "file_path": "py_sqli/app.py",
    "line_start": 11,
    "line_end": 12,
    "category": "correctness",
    "severity": "high",
    "title": "Database connection is never closed",
    "description": "conn is opened per request and never closed, leaking file handles.",
    "evidence": ['conn = sqlite3.connect("app.db")'],
    "suggested_fix": "Use `with sqlite3.connect(...) as conn:`.",
    "confidence": 0.85,
}


def _run_pipeline(db_session, monkeypatch, llm, files, contents, *, pipeline="single", **env):
    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    monkeypatch.setenv("IDO_SEMGREP_BIN", semgrep_bin() or "/nonexistent/semgrep")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from ido.core.config import get_settings

    get_settings.cache_clear()
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(
        pull=PULL, files=files, file_contents={f"{p}@{HEAD}": t for p, t in contents.items()}
    )
    result = run_pipeline(db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=gh)
    db_session.expire_all()
    post = next(c for c in gh.calls if c["op"] == "post_review")
    return result, post, job


def _audit(db_session, action: str) -> list[AuditEvent]:
    return list(db_session.scalars(select(AuditEvent).where(AuditEvent.action == action)))


@requires_semgrep
class TestPipelineWithSemgrep:
    def test_single_pipeline_posts_and_fuses(self, db_session, monkeypatch) -> None:
        files, contents = _pr_with(
            "py_sqli", "py_path_traversal", extra={"cloud.py": secret_source()}
        )
        llm = FakeLLM([{"findings": [LLM_SQLI, LLM_LOGIC], "summary": "2 issues"}])
        result, post, job = _run_pipeline(db_session, monkeypatch, llm, files, contents)

        assert result.posted
        by_loc = {(c["path"], c["line"]): c["body"] for c in post["comments"]}
        # TEST-004: static findings are in the posted review
        assert ("py_path_traversal/files.py", 13) in by_loc  # path traversal
        assert ("py_path_traversal/files.py", 20) in by_loc  # XSS
        assert ("cloud.py", 5) in by_loc and ("cloud.py", 6) in by_loc  # secrets
        # TEST-006 / fusion: Semgrep + LLM on the same SQLi line -> ONE comment
        sqli_comments = [c for c in post["comments"] if c["path"] == "py_sqli/app.py"]
        assert [c["line"] for c in sqli_comments].count(13) == 1
        sqli = by_loc[("py_sqli/app.py", 13)]
        assert "Found by Semgrep (`ido.python.sql-injection.string-built-query`, CWE-89)" in sqli
        assert "+ Reviewer agent" in sqli
        assert "🟠 **High** · `security`" in sqli  # static severity wins over the LLM's "critical"
        assert "Agent analysis (Reviewer agent)" in sqli
        # the LLM's non-security finding still posts on its own
        assert ("py_sqli/app.py", 11) in by_loc
        # secrets never echoed in a comment
        assert "AKIA" not in by_loc[("cloud.py", 5)]
        assert "Static analysis: Semgrep 1.180.0" in post["body"]

        # storage: raw tool rows + provenance on the posted finding + merge trail
        rows = list(db_session.scalars(select(StaticFindingRecord)))
        assert {r.rule_id for r in rows} >= {
            "ido.python.sql-injection.string-built-query",
            "ido.python.path-traversal.request-to-file",
            "ido.secrets.aws-access-key-id",
        }
        assert all(r.tool == "semgrep" and r.tool_version == "1.180.0" for r in rows)
        sqli_row = next(r for r in rows if r.rule_id.endswith("sql-injection.string-built-query"))
        merged = db_session.scalar(
            select(Finding).where(Finding.external_key == sqli_row.finding_key)
        )
        assert merged.gate_status == "passed" and merged.comment_id is not None
        assert merged.evidence["provenance"]["sources"] == ["semgrep", "agent:Reviewer agent"]
        llm_row = db_session.scalar(
            select(Finding).where(Finding.title == "User input concatenated into SQL query")
        )
        assert llm_row.gate_status == "rejected"
        assert llm_row.evidence["merged_into"] == merged.external_key
        fusion_check = db_session.scalar(
            select(GateCheck).where(
                GateCheck.finding_id == llm_row.id, GateCheck.check_name == "static_fusion"
            )
        )
        assert fusion_check is not None
        (event,) = _audit(db_session, "static_analysis_completed")
        assert event.payload["runs"][0]["status"] == "ok"
        assert event.payload["reportable"] >= 5

    def test_clean_pr_posts_clean_review(self, db_session, monkeypatch) -> None:
        # TEST-003: no static findings, no LLM findings -> a clean review is posted
        files, contents = _pr_with("clean")
        llm = FakeLLM([{"findings": [], "summary": "Looks fine."}])
        result, post, _ = _run_pipeline(db_session, monkeypatch, llm, files, contents)
        # what matters: a review is posted, it has no inline comments, the body
        # is the clean verdict, and Semgrep really ran and found nothing. The
        # clean layout hides background notes (static line), so check the audit.
        assert result.posted and post["comments"] == []
        assert "Ido found nothing worth your time" in post["body"]
        assert "0 findings" in post["body"]  # the receipt line
        assert "### 🔍 Ido review" not in post["body"]  # no verdict table
        assert list(db_session.scalars(select(StaticFindingRecord))) == []
        assert not [f for f in db_session.scalars(select(Finding)) if f.gate_status == "passed"]
        (event,) = _audit(db_session, "static_analysis_completed")
        assert event.payload["runs"][0]["status"] == "ok"
        assert event.payload["reportable"] == 0

    def test_multi_pipeline_static_context_and_authority(self, db_session, monkeypatch) -> None:
        files, contents = _pr_with("py_sqli")
        verifier_prompts: list[str] = []

        def selector(call: dict) -> dict:
            system = call["system"]
            if "TriageAgent" in system:
                return {"pr_type": "code", "risk_areas": [], "run_specialists": ["security"]}
            if "SpecialistAgent" in system:
                # the agents receive the static results as context
                assert 'name="static_analysis"' in call["user"]
                assert "ido.python.sql-injection.string-built-query" in call["user"]
                return {"findings": [LLM_SQLI], "summary": "sqli"}
            if "VerifierAgent" in system:
                verifier_prompts.append(call["user"])
                n = len(re.findall(r"### \d+\. F-", call["user"]))
                return {
                    "verdicts": [
                        {"index": i, "verdict": "REJECTED", "justification": "no"}
                        for i in range(1, n + 1)
                    ]
                }
            if "JudgeAgent" in system:
                keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
                return {"summary": "", "decisions": [{"external_key": k} for k in keys]}
            raise AssertionError(system[:60])

        result, post, _ = _run_pipeline(
            db_session, monkeypatch, FakeLLM(selector=selector), files, contents, pipeline="multi"
        )
        # the LLM SQLi was folded into the static finding before G2 -> the
        # verifier never saw it, and could not veto the static finding either
        assert verifier_prompts == []
        (comment,) = post["comments"]
        assert comment["line"] == 13
        assert "+ Security agent" in comment["body"]
        assert "Found by Semgrep" in comment["body"]


class TestStaticFailureDegradesGracefully:
    def test_missing_semgrep_review_still_posts(self, db_session, monkeypatch) -> None:
        files, contents = _pr_with("py_sqli")
        llm = FakeLLM([{"findings": [LLM_LOGIC], "summary": "1 issue"}])
        monkeypatch.setattr("tests.integration.test_static_tools.semgrep_bin", lambda: None)
        result, post, job = _run_pipeline(db_session, monkeypatch, llm, files, contents)
        assert result.posted
        assert [(c["path"], c["line"]) for c in post["comments"]] == [("py_sqli/app.py", 11)]
        assert "Semgrep could not complete (unavailable)" in post["body"]
        (event,) = _audit(db_session, "static_analysis_completed")
        assert event.payload["code"] == "STATIC_ANALYSIS_FAILED"
        assert event.payload["runs"][0]["status"] == "unavailable"

    def test_static_disabled(self, db_session, monkeypatch) -> None:
        files, contents = _pr_with("py_sqli")
        llm = FakeLLM([{"findings": [], "summary": ""}])
        result, post, _ = _run_pipeline(
            db_session, monkeypatch, llm, files, contents, IDO_STATIC_ENABLED="false"
        )
        assert result.posted and post["comments"] == []
        assert list(db_session.scalars(select(StaticFindingRecord))) == []


# -- CodeQL (slow) ------------------------------------------------------------------

CODEQL_EXPECTED = {
    ("py/sql-injection", "py_sqli/app.py", 13),
    ("py/path-injection", "py_path_traversal/files.py", 13),
    ("py/reflective-xss", "py_path_traversal/files.py", 20),
    ("js/reflected-xss", "js_xss/server.js", 9),
    ("js/sql-injection", "js_xss/server.js", 13),
}


@pytest.mark.codeql
@requires_codeql
class TestCodeQL:
    def test_codeql_detects_fixture_bugs_with_dataflow(self) -> None:
        files, contents = _pr_with("py_sqli", "py_path_traversal", "js_xss")
        report = _analyze(files, contents, semgrep=False, codeql=True)
        (run,) = [r for r in report.runs if r.tool == "codeql"]
        assert run.status == "ok", run.error
        assert run.version == "2.27.3"
        assert sorted(run.languages) == ["javascript", "python"]
        assert _hits(report) >= CODEQL_EXPECTED
        sqli = next(f for f in report.reportable if f.rule_id == "py/sql-injection")
        assert sqli.evidence[0].startswith("Dataflow: ")
        assert "CWE-89" in sqli.cwe and sqli.severity.value == "high"

    def test_codeql_timeout_is_isolated(self) -> None:
        files, contents = _pr_with("py_sqli")
        cfg = AnalyzerConfig(
            semgrep_enabled=False,
            codeql_enabled=True,
            codeql_bin=codeql_bin() or "",
            codeql_timeout=2,
        )
        report = StaticAnalyzer(cfg).analyze(parse_files(files), lambda p: contents[p])
        assert [r.status for r in report.runs if r.tool == "codeql"] == ["timeout"]

    @requires_semgrep
    def test_pipeline_semgrep_and_codeql_fused(self, db_session, monkeypatch) -> None:
        files, contents = _pr_with("py_sqli")
        llm = FakeLLM([{"findings": [LLM_SQLI], "summary": ""}])
        result, post, _ = _run_pipeline(
            db_session,
            monkeypatch,
            llm,
            files,
            contents,
            IDO_CODEQL_ENABLED="true",
            IDO_CODEQL_BIN=codeql_bin() or "",
            IDO_CODEQL_TIMEOUT="600",
        )
        (comment,) = [c for c in post["comments"] if c["line"] == 13]
        body = comment["body"]
        assert "CodeQL (`py/sql-injection`, CWE-89)" in body
        assert "Semgrep (`ido.python.sql-injection.string-built-query`, CWE-89)" in body
        assert "+ Reviewer agent" in body
        assert "Dataflow: line 3 -> line 10 (request)" in body, body
        assert "CodeQL 2.27.3" in post["body"]
