"""Static layer, no external tools needed: parsers, diff placement, workspace
safety, fusion, poster, and failure isolation with stand-in binaries."""

from __future__ import annotations

import stat
from pathlib import Path

from ido.db.models import FindingCategory, FindingSeverity
from ido.llm.schema import FindingDraft
from ido.review.diffmodel import parse_files, parse_patch
from ido.review.poster import format_inline_comment, format_summary
from ido.static_analysis.analyzer import AnalyzerConfig, StaticAnalyzer, place_in_diff
from ido.static_analysis.codeql import languages_for, run_codeql
from ido.static_analysis.fusion import classes_in_text, context_block, fuse
from ido.static_analysis.models import StaticFinding, StaticReport, ToolRun
from ido.static_analysis.sarif import parse_sarif, severity_from_score
from ido.static_analysis.semgrep import RULES_DIR, parse_semgrep_json, run_semgrep
from ido.static_analysis.workspace import materialize, safe_relative
from ido.verify.gate import run_gate
from tests.static_support import added_patch

PREFIX = ".".join(RULES_DIR.resolve().parts[1:]) + "."

SEMGREP_JSON = {
    "version": "1.180.0",
    "results": [
        {
            "check_id": PREFIX + "ido.python.sql-injection.string-built-query",
            "path": "app.py",
            "start": {"line": 13, "col": 5},
            "end": {"line": 13, "col": 70},
            "extra": {
                "message": "SQL query is built by string concatenation. Use parameters.",
                "severity": "ERROR",
                "lines": '    cur.execute("SELECT ... " + name + "\'")',
                "metadata": {
                    "cwe": "CWE-89: Improper Neutralization",
                    "owasp": "A03:2021 - Injection",
                    "ido_category": "security",
                    "confidence": "HIGH",
                },
            },
        },
        {  # exact duplicate match (two patterns of one rule) collapses
            "check_id": PREFIX + "ido.python.sql-injection.string-built-query",
            "path": "app.py",
            "start": {"line": 13},
            "end": {"line": 13},
            "extra": {"message": "dup", "severity": "ERROR", "metadata": {}},
        },
        {
            "check_id": PREFIX + "ido.secrets.aws-access-key-id",
            "path": "./cfg.py",
            "start": {"line": 2},
            "end": {"line": 2},
            "extra": {
                "message": "An AWS access key ID is committed in source.",
                "severity": "ERROR",
                "lines": 'KEY = "AKIA................"',
                "metadata": {"cwe": "CWE-798", "ido_secret": True},
            },
        },
        {  # hostile absolute path from tool output is dropped
            "check_id": "x",
            "path": "/etc/passwd",
            "start": {"line": 1},
            "end": {"line": 1},
            "extra": {"severity": "ERROR"},
        },
    ],
    "errors": [],
}

_STEP = {
    "location": {
        "physicalLocation": {
            "artifactLocation": {"uri": "app.py"},
            "region": {"startLine": 10},
        },
        "message": {"text": "ControlFlowNode for name"},
    }
}

SARIF = {
    "version": "2.1.0",
    "runs": [
        {
            "tool": {
                "driver": {"name": "CodeQL", "semanticVersion": "2.27.3"},
                "extensions": [
                    {
                        "name": "codeql/python-queries",
                        "rules": [
                            {
                                "id": "py/sql-injection",
                                "shortDescription": {
                                    "text": "SQL query built from user-controlled sources"
                                },
                                "fullDescription": {"text": "Building a SQL query is unsafe."},
                                "defaultConfiguration": {"level": "error"},
                                "properties": {
                                    "tags": ["security", "external/cwe/cwe-089"],
                                    "security-severity": "8.8",
                                    "precision": "high",
                                },
                            }
                        ],
                    }
                ],
            },
            "results": [
                {
                    "ruleId": "py/sql-injection",
                    "message": {"text": "This SQL query depends on a [user-provided value](1)."},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": "app.py"},
                                "region": {"startLine": 13, "startColumn": 17},
                            }
                        }
                    ],
                    "codeFlows": [
                        {
                            "threadFlows": [
                                {
                                    "locations": [
                                        _STEP,
                                        _STEP,  # repeated step on the same line collapses
                                        {
                                            "location": {
                                                "physicalLocation": {
                                                    "artifactLocation": {"uri": "app.py"},
                                                    "region": {"startLine": 13},
                                                },
                                                "message": {"text": "ControlFlowNode for BinOp"},
                                            }
                                        },
                                    ]
                                }
                            ]
                        }
                    ],
                }
            ],
        }
    ],
}

# app.py: line 10 is context, line 13 is added; line 29 is in a second hunk
APP_PATCH = "\n".join(
    [
        "--- a/app.py",
        "+++ b/app.py",
        "@@ -8,6 +8,6 @@",
        " def find_user():",
        " ",
        '     name = request.args.get("name", "")',
        '     conn = sqlite3.connect("app.db")',
        "     cur = conn.cursor()",
        '-    cur.execute("SELECT 1")',
        '+    cur.execute("SELECT id FROM users WHERE name = \'" + name + "\'")',
        "@@ -28,3 +28,3 @@",
        " def other():",
        "-    a = 1",
        "+    a = 2",
        "     return a",
    ]
)


def _app_diff():
    return [parse_patch(APP_PATCH, new_path="app.py")]


def _sf(**kw) -> StaticFinding:
    base = {
        "tool": "semgrep",
        "tool_version": "1.180.0",
        "rule_id": "ido.python.sql-injection.string-built-query",
        "title": "SQL query is built by string concatenation",
        "message": "SQL query is built by string concatenation; use parameters.",
        "severity": FindingSeverity.high,
        "category": FindingCategory.security,
        "file_path": "app.py",
        "line_start": 13,
        "line_end": 13,
        "cwe": ["CWE-89"],
        "confidence": "HIGH",
    }
    base.update(kw)
    return StaticFinding(**base)


def _draft(**kw) -> FindingDraft:
    base = {
        "file_path": "app.py",
        "line_start": 13,
        "line_end": 13,
        "category": "security",
        "severity": "critical",
        "title": "User input concatenated into SQL query",
        "description": "name flows from the request into the SQL string: SQL injection.",
        "evidence": ["cur.execute(... + name + ...)"],
        "suggested_fix": "cur.execute('... WHERE name = ?', (name,))",
        "confidence": 0.9,
    }
    base.update(kw)
    return FindingDraft(**base)


class TestParsers:
    def test_semgrep_json_normalised(self) -> None:
        found = parse_semgrep_json(SEMGREP_JSON, tool_version="1.180.0")
        assert len(found) == 2  # dup collapsed, absolute path dropped
        sqli, secret = found
        assert sqli.rule_id == "ido.python.sql-injection.string-built-query"
        assert sqli.severity == FindingSeverity.high
        assert sqli.cwe == ["CWE-89"]
        assert sqli.category == FindingCategory.security
        assert sqli.tool == "semgrep"
        assert sqli.evidence and "cur.execute" in sqli.evidence[0]
        assert secret.file_path == "cfg.py"
        assert secret.secret is True
        assert secret.evidence == []  # the matched secret line is never kept

    def test_sarif_normalised_with_dataflow(self) -> None:
        (f,) = parse_sarif(SARIF, tool="codeql")
        assert f.tool == "codeql" and f.tool_version == "2.27.3"
        assert f.rule_id == "py/sql-injection"
        assert f.severity == FindingSeverity.high  # security-severity 8.8
        assert f.cwe == ["CWE-89"]
        assert "user-provided value" in f.message and "](1)" not in f.message
        assert f.evidence == ["Dataflow: line 10 (name) -> line 13 (BinOp)"]
        assert f.flow_lines == [10, 13]
        assert f.title == "SQL query built from user-controlled sources"

    def test_severity_from_score(self) -> None:
        assert severity_from_score(9.8) == FindingSeverity.critical
        assert severity_from_score(7.0) == FindingSeverity.high
        assert severity_from_score(5.0) == FindingSeverity.medium
        assert severity_from_score(1.0) == FindingSeverity.low

    def test_codeql_languages(self) -> None:
        assert languages_for(["a.py", "b.ts", "c.go", "d.jsx"]) == ["python", "javascript"]


class TestPlacement:
    def test_changed_line_is_reportable(self) -> None:
        (f,) = place_in_diff([_sf()], _app_diff())
        assert f.in_hunk and f.on_changed_line and f.reportable

    def test_context_line_is_touched_only(self) -> None:
        (f,) = place_in_diff([_sf(line_start=10, line_end=10)], _app_diff())
        assert f.in_hunk and not f.on_changed_line and not f.reportable

    def test_dataflow_through_changed_line_is_reportable(self) -> None:
        (f,) = place_in_diff([_sf(line_start=10, line_end=10, flow_lines=[13, 10])], _app_diff())
        assert f.flow_touches_change and f.reportable

    def test_outside_hunks_and_untouched_files(self) -> None:
        placed = place_in_diff(
            [_sf(line_start=50, line_end=50), _sf(file_path="other.py")], _app_diff()
        )
        assert len(placed) == 1  # other.py is not in the PR: dropped
        assert not placed[0].in_hunk and not placed[0].reportable

    def test_multiline_match_anchors_on_first_line(self) -> None:
        (f,) = place_in_diff([_sf(line_start=13, line_end=20)], _app_diff())
        assert f.in_hunk and f.line_end == 13

    def test_report_summary_line(self) -> None:
        rep = StaticReport(
            runs=[
                ToolRun(tool="semgrep", status="ok", version="1.180.0"),
                ToolRun(tool="codeql", status="timeout"),
            ],
            findings=place_in_diff([_sf(), _sf(line_start=10, line_end=10)], _app_diff()),
        )
        line = rep.summary_line()
        assert "Semgrep 1.180.0" in line and "CodeQL could not complete (timeout)" in line
        assert "1 finding(s) on changed lines" in line and "1 more in touched files" in line


class TestWorkspace:
    def test_hostile_paths_never_escape(self, tmp_path: Path) -> None:
        names = ["../evil.py", "/etc/passwd", "a/../../b.py", ".git/config", "ok/x.py", "c\\d"]
        files = parse_files(
            [{"filename": n, "status": "added", "patch": added_patch(n, "x = 1")} for n in names]
        )
        root = tmp_path / "ws"
        root.mkdir()
        ws = materialize(files, lambda p: "x = 1\n", root)
        assert ws.written == ["ok/x.py"]
        assert {p for p, r in ws.skipped if r == "unsafe path"} == set(names) - {"ok/x.py"}
        assert not (tmp_path / "evil.py").exists()
        assert safe_relative("src/app.py") is not None

    def test_one_failed_fetch_skips_one_file(self, tmp_path: Path) -> None:
        files = parse_files(
            [
                {"filename": "a.py", "status": "added", "patch": added_patch("a.py", "a")},
                {"filename": "b.py", "status": "added", "patch": added_patch("b.py", "b")},
            ]
        )

        def fetch(path: str) -> str:
            if path == "a.py":
                raise RuntimeError("404")
            return "b = 1\n"

        ws = materialize(files, fetch, tmp_path)
        assert ws.written == ["b.py"]
        assert ws.skipped == [("a.py", "fetch failed: RuntimeError")]


def _fake_bin(tmp_path: Path, name: str, script: str) -> str:
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + script + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


class TestFailureIsolation:
    def test_missing_binary_is_unavailable(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        run, found = run_semgrep(tmp_path, ["a.py"], binary=str(tmp_path / "nope"))
        assert run.status == "unavailable" and found == []

    def test_hanging_tool_times_out(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        binary = _fake_bin(
            tmp_path, "semgrep", 'case "$1" in --version) echo 1.180.0;; esac\nsleep 30'
        )
        run, found = run_semgrep(tmp_path, ["a.py"], binary=binary, timeout=6)
        assert run.status == "timeout" and found == []
        assert run.duration_s < 15

    def test_garbage_output_is_failed(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        binary = _fake_bin(tmp_path, "semgrep", "echo 'not json'; echo boom >&2; exit 2")
        run, found = run_semgrep(tmp_path, ["a.py"], binary=binary)
        assert run.status == "failed" and found == []
        assert "boom" in run.error

    def test_codeql_failure_isolated(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        binary = _fake_bin(tmp_path, "codeql", "echo 'CodeQL release 2.27.3'; exit 3")
        run, found = run_codeql(tmp_path, ["a.py"], binary=binary, timeout=20)
        assert run.status == "failed" and found == []

    def test_secrets_not_inherited_by_tools(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "should-not-leak")
        (tmp_path / "a.py").write_text("x = 1\n")
        out = tmp_path / "env.txt"
        binary = _fake_bin(tmp_path, "semgrep", f'env > {out}; echo "{{}}"')
        run_semgrep(tmp_path, ["a.py"], binary=binary)
        assert "should-not-leak" not in out.read_text()
        assert "SEMGREP_SEND_METRICS=off" in out.read_text()

    def test_analyzer_never_raises(self, tmp_path: Path) -> None:
        cfg = AnalyzerConfig(semgrep_bin=str(tmp_path / "missing"), codeql_enabled=True)
        cfg.codeql_bin = str(tmp_path / "missing-codeql")
        report = StaticAnalyzer(cfg).analyze(_app_diff(), lambda p: "x = 1\n")
        assert {r.tool: r.status for r in report.runs} == {
            "semgrep": "unavailable",
            "codeql": "unavailable",
        }
        assert report.findings == []
        assert "could not complete" in report.summary_line()


class TestFusion:
    def _report(self, *findings: StaticFinding) -> StaticReport:
        return StaticReport(
            runs=[ToolRun(tool="semgrep", status="ok", version="1.180.0")],
            findings=place_in_diff(list(findings), _app_diff()),
        )

    def test_static_and_llm_same_line_and_class_merge(self) -> None:
        gate = run_gate([_draft()], _app_diff(), min_confidence=0.55, max_inline_comments=8)
        fusion = fuse(gate, self._report(_sf()), _app_diff(), agent_of=lambda g: "Security agent")
        post = fusion.attach(gate, max_inline=8)

        assert len(post) == 1  # one comment, not two
        merged = post[0]
        assert merged.provenance["sources"] == ["semgrep", "agent:Security agent"]
        # static stays authoritative for classification; agent narrative appended
        assert merged.draft.severity == FindingSeverity.high
        assert merged.draft.title.startswith("SQL query is built")
        assert "Agent analysis (Security agent)" in merged.draft.description
        assert merged.draft.suggested_fix.startswith("cur.execute")
        llm = next(g for g in gate.gated if g is not merged)
        assert llm.gate_status == "rejected"
        assert any(c.check_name == "static_fusion" for c in llm.checks)

        body = format_inline_comment(merged)
        assert "Found by Semgrep (`ido.python.sql-injection.string-built-query`, CWE-89)" in body
        assert "+ Security agent" in body
        assert "static analysis (deterministic)" in body

    def test_different_class_same_line_not_merged(self) -> None:
        other = _draft(
            category="correctness",
            severity="medium",
            title="Connection is never closed",
            description="conn leaks when the handler returns; use a context manager.",
        )
        gate = run_gate([other], _app_diff(), min_confidence=0.55, max_inline_comments=8)
        fusion = fuse(gate, self._report(_sf()), _app_diff())
        post = fusion.attach(gate, max_inline=8)
        assert len(post) == 2 and fusion.merges == []
        assert post[0].provenance["static"]  # static leads the post order

    def test_semgrep_and_codeql_cluster_into_one(self) -> None:
        cq = _sf(
            tool="codeql",
            tool_version="2.27.3",
            rule_id="py/sql-injection",
            title="SQL query built from user-controlled sources",
            flow_lines=[10, 13],
            evidence=["Dataflow: line 10 (name) -> line 13 (BinOp)"],
        )
        gate = run_gate([], _app_diff(), min_confidence=0.55, max_inline_comments=8)
        fusion = fuse(gate, self._report(_sf(), cq), _app_diff())
        assert len(fusion.static) == 1
        g = fusion.static[0]
        assert sorted(g.provenance["sources"]) == ["codeql", "semgrep"]
        assert g.draft.title.startswith("SQL query built from user")  # dataflow primary
        assert "Dataflow: line 10" in g.draft.evidence[0]

    def test_static_ignores_llm_confidence_floor_and_budget_counts(self) -> None:
        static = [_sf(line_start=13), _sf(rule_id="ido.x.other", cwe=["CWE-78"], line_start=13)]
        gate = run_gate([_draft()], _app_diff(), min_confidence=0.99, max_inline_comments=1)
        fusion = fuse(gate, self._report(*static), _app_diff())
        post = fusion.attach(gate, max_inline=1)
        assert len(post) == 2 and all(g.passed for g in post)
        budget = [
            next(c for c in g.checks if c.check_name == "comment_budget").result.value for g in post
        ]
        assert budget == ["pass", "warn"]

    def test_touched_only_findings_never_posted(self) -> None:
        gate = run_gate([], _app_diff(), min_confidence=0.55, max_inline_comments=8)
        fusion = fuse(gate, self._report(_sf(line_start=10, line_end=10)), _app_diff())
        assert fusion.static == []

    def test_llm_cannot_forge_static_provenance(self) -> None:
        forged = _draft().model_dump() | {"provenance": {"static": [{"tool": "semgrep"}]}}
        draft = FindingDraft.model_validate(forged)  # extra key is ignored
        gate = run_gate([draft], _app_diff(), min_confidence=0.55, max_inline_comments=8)
        assert gate.gated[0].provenance == {}

    def test_keyword_classes_and_context_block(self) -> None:
        assert classes_in_text("Possible SQL injection via f-string") == {"CWE-89"}
        assert "CWE-22" in classes_in_text("path traversal with ../")
        block = context_block(self._report(_sf()))
        assert "app.py:13" in block and "ido.python.sql-injection" in block

    def test_summary_mentions_static(self) -> None:
        # a clean PR is one line + receipt (P0-4); the static line rides with a caveat
        text = format_summary(
            postable=[],
            rejected_count=0,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v1",
            model_id="m",
            static_line="Static analysis: Semgrep 1.180.0. 0 finding(s) on changed lines.",
            truncated=True,
        )
        assert "Static analysis: Semgrep 1.180.0" in text
