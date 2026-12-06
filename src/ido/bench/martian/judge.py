"""Run Martian's own judging and scoring code, unmodified, on Ido's reviews.

A fresh workspace per run mirrors Martian's `offline/` layout:

    workspace/
      code_review_benchmark/   copied from the pinned checkout (their code)
      analysis/score_profiles.py
      golden_comments/
      results/benchmark_data.json        the selected PRs, golden comments from
                                         THEIR benchmark_data.json, one review
                                         per PR with tool "ido"
      results/<judge>/{candidates,dedup_groups,evaluations}.json
                                         their published files for this judge
                                         model, so other tools' scores sit in
                                         the same table (same judge, same PRs)

Then, with cwd=workspace and MARTIAN_BASE_URL pointing at the local gateway:

    python -m code_review_benchmark.step2_extract_comments    --tool ido
    python -m code_review_benchmark.step2_5_dedup_candidates  --tool ido
    python -m code_review_benchmark.step3_judge_comments      --tool ido
    python analysis/score_profiles.py --model <judge> --beta 1 --all-profiles   (log)
    + a small driver that calls their score_tools() for every profile (JSON)

`--tool ido` makes their steps touch only Ido's entries; published entries of
other tools are kept as they are (never re-judged, never billed).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ido.bench.martian.gateway import SpendMeter

TOOL = "ido"
STEPS = (
    ("extract", "code_review_benchmark.step2_extract_comments"),
    ("dedup", "code_review_benchmark.step2_5_dedup_candidates"),
    ("judge", "code_review_benchmark.step3_judge_comments"),
)
STEP_TIMEOUT_S = 3600

# Runs inside the judge venv with cwd=workspace: imports THEIR score_profiles.py
# by path and prints score_tools() for every profile, restricted to the given PRs.
SCORE_DRIVER = r"""
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("score_profiles", "analysis/score_profiles.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
model_dir, beta, urls = sys.argv[1], float(sys.argv[2]), json.loads(sys.argv[3])
evaluations = json.loads((Path("results") / model_dir / "evaluations.json").read_text())
evaluations = {u: v for u, v in evaluations.items() if u in set(urls)}
cats = mod._load_golden_categories(Path("results"))
out = {p: mod.score_tools(evaluations, cats, p, beta) for p in mod.PROFILE_CATEGORIES}
json.dump(out, sys.stdout)
"""


def sanitize_model_name(model: str) -> str:
    """Martian's model -> results directory rule (copied from their scripts)."""
    return model.strip().replace("/", "_")


@dataclass
class JudgeOutcome:
    completed: bool
    stopped_reason: str = ""
    scores: dict[str, dict[str, dict]] = field(default_factory=dict)  # profile -> tool -> metrics
    scores_f2: dict[str, dict[str, dict]] = field(default_factory=dict)
    ido_evaluations: dict[str, dict] = field(default_factory=dict)  # pr url -> their result
    logs: dict[str, str] = field(default_factory=dict)  # step -> log path


def ensure_judge_env(offline: Path, data_dir: Path, *, uv: str | None = None) -> Path:
    """A venv with Martian's locked dependencies (`uv sync --frozen`), inside
    data_dir so `ido martian clean` removes it. Returns its python."""
    venv = data_dir.absolute() / "judge-venv"
    python = venv / "bin" / "python"
    if python.exists():
        return python
    uv_bin = uv or os.environ.get("IDO_UV") or shutil.which("uv")
    if not uv_bin:
        raise RuntimeError("uv not found: pass --uv /path/to/uv (or set IDO_UV)")
    env = {
        **_base_env(),
        "UV_PROJECT_ENVIRONMENT": str(venv.resolve()),
        "UV_CACHE_DIR": str((data_dir / "uv-cache").resolve()),
    }
    subprocess.run(  # noqa: S603 - fixed argv
        [uv_bin, "sync", "--frozen", "--no-dev", "--no-install-project", "--project", str(offline)],
        check=True,
        env=env,
        capture_output=True,
        timeout=900,
    )
    shutil.rmtree(data_dir / "uv-cache", ignore_errors=True)
    return python


def _base_env() -> dict[str, str]:
    """Only what a subprocess needs: no IDO_* or provider secrets leak to it."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "SYSTEMROOT")
    return {k: os.environ[k] for k in keep if k in os.environ}


def ido_review_entry(comments: list[dict]) -> dict:
    """One benchmark_data review for Ido, in the shape their step 1 writes."""
    return {
        "tool": TOOL,
        "repo_name": "ido-offline",
        "pr_url": None,
        "review_comments": [
            {
                "path": c.get("path"),
                "line": c.get("line"),
                "body": c["body"],
                "created_at": None,
            }
            for c in comments
            if c.get("body")
        ],
    }


def build_workspace(
    offline: Path,
    workspace: Path,
    *,
    reviews: dict[str, list[dict]],
    judge_model: str,
) -> Path:
    """reviews: Martian PR url -> Ido's posted comments ({path, line, body})."""
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    shutil.copytree(offline / "code_review_benchmark", workspace / "code_review_benchmark")
    shutil.copytree(offline / "golden_comments", workspace / "golden_comments")
    (workspace / "analysis").mkdir()
    shutil.copy2(offline / "analysis" / "score_profiles.py", workspace / "analysis")
    results = workspace / "results"
    results.mkdir()
    published = json.loads((offline / "results" / "benchmark_data.json").read_text("utf-8"))
    data: dict[str, Any] = {}
    for url, comments in reviews.items():
        if url not in published:
            raise ValueError(f"{url} is not in Martian's benchmark_data.json")
        entry = {k: v for k, v in published[url].items() if k != "reviews"}
        entry["reviews"] = [ido_review_entry(comments)]
        data[url] = entry
    (results / "benchmark_data.json").write_text(json.dumps(data, indent=1), "utf-8")
    model_dir = sanitize_model_name(judge_model)
    src = offline / "results" / model_dir
    dst = results / model_dir
    dst.mkdir()
    for name in ("candidates.json", "dedup_groups.json", "evaluations.json"):
        if (src / name).is_file():
            published_file = json.loads((src / name).read_text("utf-8"))
            for per_tool in published_file.values():
                if isinstance(per_tool, dict):
                    per_tool.pop(TOOL, None)  # never inherit a stale "ido" entry
            (dst / name).write_text(json.dumps(published_file), "utf-8")
    return workspace


def _run_step(
    python: Path,
    argv: list[str],
    workspace: Path,
    env: dict[str, str],
    log: Path,
    meter: SpendMeter,
    timeout: float,
) -> str:
    """Run one of their steps; '' on success, else why it stopped."""
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.Popen(  # noqa: S603 - argv built here
            [str(python), *argv], cwd=workspace, env=env, stdout=fh, stderr=subprocess.STDOUT
        )
        start = time.monotonic()
        while proc.poll() is None:
            if meter.tripped:
                proc.terminate()
                proc.wait(timeout=30)
                return f"spend cap ${meter.cap_usd:.2f} reached; step stopped"
            if time.monotonic() - start > timeout:
                proc.kill()
                proc.wait(timeout=30)
                return f"timed out after {timeout:.0f}s"
            time.sleep(0.2)
    if proc.returncode != 0:
        return f"exit code {proc.returncode} (see {log})"
    return ""


def _score(
    python: Path, workspace: Path, env: dict[str, str], model_dir: str, beta: float, urls: list[str]
) -> dict:
    out = subprocess.run(  # noqa: S603
        [str(python), "-c", SCORE_DRIVER, model_dir, str(beta), json.dumps(urls)],
        cwd=workspace,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return dict(json.loads(out.stdout))


def run_judge(
    workspace: Path,
    *,
    python: Path,
    gateway_url: str,
    gateway_secret: str,
    judge_model: str,
    meter: SpendMeter,
    urls: list[str],
    log_dir: Path,
    step_timeout: float = STEP_TIMEOUT_S,
) -> JudgeOutcome:
    log_dir.mkdir(parents=True, exist_ok=True)
    # absolute, not resolved: a venv python is a symlink that must stay one
    python = python.absolute()
    env = {
        **_base_env(),
        "MARTIAN_API_KEY": gateway_secret,
        "MARTIAN_BASE_URL": gateway_url,
        "MARTIAN_MODEL": judge_model,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    outcome = JudgeOutcome(completed=False)
    for step, module in STEPS:
        log = log_dir / f"{step}.log"
        outcome.logs[step] = str(log)
        why = _run_step(
            python, ["-m", module, "--tool", TOOL], workspace, env, log, meter, step_timeout
        )
        if why:
            outcome.stopped_reason = f"{step}: {why}"
            return outcome
    model_dir = sanitize_model_name(judge_model)
    table_log = log_dir / "score_profiles.log"
    outcome.logs["score_profiles"] = str(table_log)
    with table_log.open("w", encoding="utf-8") as fh:
        subprocess.run(  # noqa: S603 - their published CLI, logged verbatim
            [
                str(python),
                "analysis/score_profiles.py",
                "--model",
                model_dir,
                "--beta",
                "1",
                "--all-profiles",
            ],
            cwd=workspace,
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
            timeout=300,
            check=False,
        )
    outcome.scores = _score(python, workspace, env, model_dir, 1.0, urls)
    outcome.scores_f2 = _score(python, workspace, env, model_dir, 2.0, urls)
    evaluations = json.loads((workspace / "results" / model_dir / "evaluations.json").read_text())
    outcome.ido_evaluations = {
        u: evaluations[u][TOOL] for u in urls if TOOL in evaluations.get(u, {})
    }
    errors = sum(int(e.get("errors_count", 0)) for e in outcome.ido_evaluations.values())
    missing = [u for u in urls if u not in outcome.ido_evaluations]
    if errors or missing:
        outcome.stopped_reason = (
            f"judge incomplete: {errors} judge-call errors, {len(missing)} PRs not evaluated"
        )
        return outcome
    outcome.completed = True
    return outcome
