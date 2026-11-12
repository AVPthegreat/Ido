"""MCP layer: the five context tools over a real MCP session.

In-process tests use the SDK's in-memory transport (a full MCP handshake,
tools/list and tools/call round trips); one test spawns the real stdio server
as a child process on a throwaway local git repository.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import StdioServerParameters

from ido.github.fake import FakeGitHubClient
from ido.mcp import tools as tools_mod
from ido.mcp.client import McpContextClient, McpToolError
from ido.mcp.server import build_server
from ido.mcp.tools import IdoContextTools, ToolError, validate_path, validate_ref

REPO = "acme/shop"
HEAD = "a" * 40

PATCH = """\
@@ -1,3 +1,8 @@
 from shop.db import get_conn
+from shop.helpers import clean_term


 def search(term):
+    conn = get_conn()
+    cur = conn.cursor()
+    cur.execute("SELECT * FROM p WHERE name = '" + clean_term(term) + "'")
+    return cur.fetchall()
"""

PULL = {
    "number": 5,
    "title": "Search",
    "body": "",
    "head": {"sha": HEAD, "ref": "feat"},
    "base": {"sha": "b" * 40, "ref": "main"},
}


def _fake() -> FakeGitHubClient:
    return FakeGitHubClient(
        pull=PULL,
        files=[{"filename": "shop/search.py", "status": "modified", "patch": PATCH}],
        file_contents={
            f"shop/search.py@{HEAD}": "line\n" * 500,
            f"shop/helpers.py@{HEAD}": "def clean_term(t):\n    return t.strip()\n",
        },
    )


def _client(**kw) -> McpContextClient:
    tools = IdoContextTools(source=_fake(), allowed_repos={REPO}, **kw)
    return McpContextClient(build_server(tools))


def test_server_lists_the_five_tools() -> None:
    assert sorted(_client().list_tool_names()) == [
        "find_related_files",
        "get_file_at_ref",
        "get_pr_diff",
        "get_repo_learnings",
        "get_static_findings",
    ]


def test_get_pr_diff_round_trip() -> None:
    out = _client().call("get_pr_diff", {"repo": REPO, "pr_number": 5})
    assert out["head_sha"] == HEAD
    assert out["files"][0]["path"] == "shop/search.py"
    assert "cur.execute" in out["files"][0]["patch"]
    assert out["truncated"] is False


def test_get_file_at_ref_caps_lines_and_reports_missing() -> None:
    client = _client()
    got, missing = client.call_many(
        [
            (
                "get_file_at_ref",
                {"repo": REPO, "path": "shop/search.py", "ref": HEAD, "max_lines": 10},
            ),
            ("get_file_at_ref", {"repo": REPO, "path": "nope.py", "ref": HEAD}),
        ]
    )
    assert isinstance(got, dict) and got["found"] and got["truncated"]
    assert got["total_lines"] == 500 and got["content"].count("\n") == 9
    assert isinstance(missing, dict) and missing["found"] is False


@pytest.mark.parametrize(
    "args",
    [
        {"repo": REPO, "path": "../../etc/passwd", "ref": HEAD},
        {"repo": REPO, "path": "/etc/passwd", "ref": HEAD},
        {"repo": REPO, "path": "a.py", "ref": "--output=/tmp/x"},
        {"repo": "other/repo", "path": "a.py", "ref": HEAD},
    ],
)
def test_refused_calls_are_mcp_tool_errors(args: dict) -> None:
    with pytest.raises(McpToolError):
        _client().call("get_file_at_ref", args)


def test_find_related_files_traces_imports() -> None:
    out = _client().call("find_related_files", {"repo": REPO, "pr_number": 5})
    assert out["ref"] == HEAD
    assert [r["path"] for r in out["related"]] == ["shop/helpers.py"]


def test_static_findings_builtin_and_registered_providers(monkeypatch) -> None:
    monkeypatch.setattr(tools_mod, "_STATIC_PROVIDERS", [])

    def extra(files, repo, head_sha):
        return [{"file_path": "shop/search.py", "line": 7, "rule": "x.rule", "source": "extra"}]

    def broken(files, repo, head_sha):
        raise RuntimeError("boom")

    tools_mod.register_static_provider("extra", extra)
    tools_mod.register_static_provider("broken", broken)
    out = _client().call("get_static_findings", {"repo": REPO, "pr_number": 5})
    rules = {(f["rule"], f["line"]) for f in out["findings"]}
    assert ("sql-concat", 8) in rules
    assert ("x.rule", 7) in rules
    assert out["sources"] == ["ido-signals", "extra"]
    assert out["errors"] == ["broken: RuntimeError"]
    # tool output carries no code text (it is rendered as trusted context)
    assert all("text" not in f for f in out["findings"])


def test_repo_learnings_from_database(db_session) -> None:
    from ido.db.models import Installation, Learning, Repository
    from ido.mcp.tools import db_learnings_provider

    inst = Installation(installation_id=1, account_login="acme", account_type="Organization")
    db_session.add(inst)
    db_session.flush()
    repo = Repository(github_repo_id=9, installation_id=inst.id, full_name=REPO)
    other = Repository(github_repo_id=10, installation_id=inst.id, full_name="acme/other")
    db_session.add_all([repo, other])
    db_session.flush()
    db_session.add_all(
        [
            Learning(
                repository_id=repo.id,
                file_path="shop/search.py",
                line_bucket=1,
                fingerprint="injection sql",
                source="verifier",
                source_ref="F-1",
            ),
            Learning(
                repository_id=other.id,
                file_path="x.py",
                line_bucket=0,
                fingerprint="must not leak",
                source="verifier",
                source_ref="F-2",
            ),
        ]
    )
    db_session.commit()
    client = _client(learnings_provider=db_learnings_provider(lambda: db_session, close=False))
    out = client.call("get_repo_learnings", {"repo": REPO})
    assert out["available"] is True
    assert [lr["fingerprint"] for lr in out["learnings"]] == ["injection sql"]


def test_learnings_unavailable_without_provider() -> None:
    out = _client().call("get_repo_learnings", {"repo": REPO})
    assert out == {"repo": REPO, "available": False, "learnings": []}


def test_validators() -> None:
    assert validate_path("src/a.py") == "src/a.py"
    for bad in ["", "a/../b", "./a", "a//b", "a?x=1", "C:x", "-rf"]:
        with pytest.raises(ToolError):
            validate_path(bad)
    assert validate_ref("main") == "main" and validate_ref(HEAD) == HEAD
    for bad in ["-x", "a..b", "a b", ""]:
        with pytest.raises(ToolError):
            validate_ref(bad)


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **_GIT_ENV},
    ).stdout


@pytest.fixture
def local_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "util.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "pkg" / "api.py").write_text("from pkg.util import add\n\nX = add(1, 2)\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "pkg" / "util.py").write_text(
        "import os\n\ndef add(a, b):\n    os.system('echo ' + str(a))\n    return a + b\n"
    )
    _git(repo, "commit", "-qam", "change util")
    return repo


def test_stdio_server_on_local_repo(local_repo: Path) -> None:
    """The real `python -m ido.mcp.server` child process, spoken to over stdio."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ido.mcp.server", "--local-repo", str(local_repo), "--base", "main"],
    )
    client = McpContextClient(params, timeout_seconds=60)
    assert client.transport == "stdio"
    diff, at_ref, related = client.call_many(
        [
            ("get_pr_diff", {"repo": "local/repo", "pr_number": 0}),
            ("get_file_at_ref", {"repo": "local/repo", "path": "pkg/util.py", "ref": "main"}),
            ("find_related_files", {"repo": "local/repo", "pr_number": 0}),
        ]
    )
    assert isinstance(diff, dict) and [f["path"] for f in diff["files"]] == ["pkg/util.py"]
    assert diff["title"] == "change util"
    assert isinstance(at_ref, dict) and "os.system" not in at_ref["content"]
    assert isinstance(related, dict)
    assert {"path": "pkg/api.py", "reason": "imports changed module (pkg.util)"} in related[
        "related"
    ]
