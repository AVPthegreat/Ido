"""Helpers for the static-analysis tests: tool discovery + fixture repos as PRs."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "static"


def semgrep_bin() -> str | None:
    return os.environ.get("IDO_SEMGREP_BIN") or shutil.which("semgrep")


def codeql_bin() -> str | None:
    return os.environ.get("IDO_CODEQL_BIN") or shutil.which("codeql")


requires_semgrep = pytest.mark.skipif(
    semgrep_bin() is None, reason="semgrep not installed (set IDO_SEMGREP_BIN)"
)
requires_codeql = pytest.mark.skipif(
    codeql_bin() is None, reason="codeql not installed (set IDO_CODEQL_BIN)"
)


def added_patch(path: str, text: str) -> str:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n"


def secret_source() -> str:
    """A file with a hardcoded AWS key + LLM key, built at runtime so no
    secret-shaped literal is ever committed to this repository."""
    aws = "AKIA" + "Q3EXAMPLE" + "7XK2ZT4P"[:7]
    llm = "sk-" + "proj-" + "x7" * 20
    return (
        "import boto3\n"
        "\n"
        "\n"
        "def client():\n"
        f'    key_id = "{aws}"\n'
        f'    openai_key = "{llm}"\n'
        "    return boto3.client('s3', aws_access_key_id=key_id), openai_key\n"
    )


def fixture_pr(name: str, prefix: str = "") -> tuple[list[dict], dict[str, str]]:
    """Every file under fixtures/static/<name> as an 'added' PR file.

    Returns (github files listing, {path: head content}).
    """
    root = FIXTURES / name
    files: list[dict] = []
    contents: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = prefix + p.relative_to(root).as_posix()
        text = p.read_text(encoding="utf-8")
        files.append({"filename": rel, "status": "added", "patch": added_patch(rel, text)})
        contents[rel] = text
    return files, contents


def files_from_sources(sources: dict[str, str]) -> tuple[list[dict], dict[str, str]]:
    files = [
        {"filename": p, "status": "added", "patch": added_patch(p, t)} for p, t in sources.items()
    ]
    return files, dict(sources)
