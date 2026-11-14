"""PR-Agent baseline runner (spec: compare against PR-Agent; TRD "PR-Agent").

PR-Agent (The-PR-Agent/pr-agent, MIT, pinned in
eval/baselines/pr_agent/requirements.txt) runs in its OWN virtualenv, created
by scripts/setup_pr_agent_baseline.sh. For each case this module builds a
throwaway git repo (branch `main` = base files, branch `case` = head files),
runs eval/baselines/pr_agent/driver.py there with PR-Agent's `/review`, and
turns PR-Agent's "key issues to review" into posted findings for the same
scorer Ido is measured with.

    IDO_PRAGENT_PYTHON=/path/to/pragent-venv/bin/python
    IDO_PRAGENT_MODEL=anthropic/claude-sonnet-5-5   # any LiteLLM model id
    (+ the provider key PR-Agent/LiteLLM reads, e.g. ANTHROPIC_API_KEY)
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ido.bench.metrics import CaseResult

if TYPE_CHECKING:
    from ido.bench.runner import BenchCase

DRIVER = Path(__file__).resolve().parents[3] / "eval" / "baselines" / "pr_agent" / "driver.py"
CASE_TIMEOUT_S = 300

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "ido-bench",
    "GIT_AUTHOR_EMAIL": "bench@ido.invalid",
    "GIT_COMMITTER_NAME": "ido-bench",
    "GIT_COMMITTER_EMAIL": "bench@ido.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={**os.environ, **_GIT_ENV},
        timeout=60,
    )


def materialize(case: BenchCase, root: Path) -> Path:
    """A git repo whose `main` is the case base and whose checked-out `case` is its head."""
    repo = root / case.case_id
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    for path, text in case.base_files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    (repo / "README.md").write_text(f"bench case {case.case_id}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "case")
    for path in case.base_files:
        if path not in case.head_files:
            (repo / path).unlink()
    for path, text in case.head_files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", case.pr_title or "change")
    return repo


def issues_to_posted(issues: list[dict]) -> list[dict]:
    return [
        {
            "file_path": i["file"],
            "line_start": max(1, int(i.get("start_line") or 1)),
            "line_end": max(1, int(i.get("end_line") or i.get("start_line") or 1)),
            "category": "pr-agent",
            "title": i.get("header", ""),
            "body": str(i.get("issue_content", ""))[:600],
            "agent": "pr-agent",
            "evidence": [],
        }
        for i in issues
        if i.get("file")
    ]


def run_pragent_case(case: BenchCase, *, python: str, fake: bool, model: str) -> CaseResult:
    start = time.perf_counter()
    error = ""
    data: dict = {}
    with tempfile.TemporaryDirectory(prefix="ido-bench-pragent-") as tmp:
        try:
            repo = materialize(case, Path(tmp))
            cmd = [python, "-I", str(DRIVER), "--target", "main"]
            if fake:
                cmd.append("--fake")
            if model:
                cmd += ["--model", model]
            proc = subprocess.run(
                cmd,
                cwd=repo,
                capture_output=True,
                text=True,
                timeout=CASE_TIMEOUT_S,
                env={**os.environ, **_GIT_ENV},
            )
            last = (proc.stdout.strip().splitlines() or [""])[-1]
            data = json.loads(last) if last.startswith("{") else {}
            error = data.get("error", "") if data else f"driver exit {proc.returncode}"
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
    usage = data.get("usage") or {}
    cost = None if fake else (float(usage["cost_usd"]) if usage.get("cost_usd") else None)
    return CaseResult(
        case_id=case.case_id,
        split=case.split,
        group=case.group,
        bugs=case.ground_truth,
        posted=issues_to_posted(data.get("issues") or []),
        latency_ms=round((time.perf_counter() - start) * 1000, 1),
        cost_usd=0.0 if fake else cost,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        error=error,
    )


def run_pragent_cases(
    cases: list[BenchCase], *, python: str | None, fake: bool
) -> list[CaseResult]:
    python = python or os.environ.get("IDO_PRAGENT_PYTHON", "")
    if not python or not Path(python).exists():
        raise RuntimeError(
            "the PR-Agent baseline needs its own virtualenv: run "
            "scripts/setup_pr_agent_baseline.sh and set IDO_PRAGENT_PYTHON"
        )
    model = os.environ.get("IDO_PRAGENT_MODEL", "")
    if not fake and not model:
        raise RuntimeError("set IDO_PRAGENT_MODEL (a LiteLLM model id) for a real PR-Agent run")
    return [run_pragent_case(c, python=python, fake=fake, model=model) for c in cases]
