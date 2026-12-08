"""Martian bench harness end to end on a miniature benchmark tree: real Ido
pipeline (fake LLM), real gateway, Martian-shaped stub steps run as subprocesses."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

from ido.bench.martian import dataset, judge, run
from ido.bench.martian.gateway import FakeJudgeBackend, Gateway, SpendMeter
from ido.bench.runner import SpendCeilingReached
from ido.github.fake import FakeGitHubClient
from tests.martian_support import JUDGE, JUDGE_DIR, FakeRunner, make_offline, pr_url

PY = Path(sys.executable)
HEAD, BASE = "h" * 40, "b" * 40


def _meter() -> SpendMeter:
    return SpendMeter(cap_usd=0.0, input_usd_per_mtok=0.0, output_usd_per_mtok=0.0)


def _reviews(*urls: str) -> dict[str, list[dict]]:
    return {
        u: [{"path": "app.py", "line": 2, "body": "eval of user input is unsafe"}] for u in urls
    }


# --- workspace + their steps --------------------------------------------------------


def test_build_workspace_layout(tmp_path: Path) -> None:
    offline = make_offline(tmp_path)
    url = pr_url("sentry", 1)
    ws = judge.build_workspace(offline, tmp_path / "ws", reviews=_reviews(url), judge_model=JUDGE)
    data = json.loads((ws / "results" / "benchmark_data.json").read_text())
    assert list(data) == [url]
    assert data[url]["reviews"] == [judge.ido_review_entry(_reviews(url)[url])]
    assert data[url]["reviews"][0]["tool"] == "ido"
    assert data[url]["golden_comments"][0]["category"] == "security"
    ev = json.loads((ws / "results" / JUDGE_DIR / "evaluations.json").read_text())
    assert "ido" not in ev[url] and "rival" in ev[url]  # stale ido entry dropped
    assert (ws / "code_review_benchmark" / "step3_judge_comments.py").is_file()
    assert (ws / "analysis" / "score_profiles.py").is_file()
    # rebuilding replaces the workspace
    judge.build_workspace(offline, ws, reviews=_reviews(url), judge_model="other/model")
    assert (ws / "results" / "other_model").is_dir()
    assert not (ws / "results" / JUDGE_DIR).exists()
    with pytest.raises(ValueError, match="not in Martian"):
        judge.build_workspace(offline, ws, reviews=_reviews("https://x/y"), judge_model=JUDGE)


def test_ido_review_entry_drops_empty_bodies() -> None:
    entry = judge.ido_review_entry(
        [{"path": None, "line": None, "body": "summary"}, {"path": "a.py", "line": 1, "body": ""}]
    )
    assert entry["review_comments"] == [
        {"path": None, "line": None, "body": "summary", "created_at": None}
    ]


def _run_judge(ws: Path, urls: list[str], meter: SpendMeter | None = None, **kw):  # type: ignore[no-untyped-def]
    m = meter or _meter()
    with Gateway(FakeJudgeBackend(m)) as gw:
        return judge.run_judge(
            ws,
            python=PY,
            gateway_url=gw.base_url,
            gateway_secret=gw.secret,
            judge_model=JUDGE,
            meter=m,
            urls=urls,
            log_dir=ws.parent / "logs",
            **kw,
        )


def test_run_judge_scores_with_their_code_and_no_secret_leak(tmp_path: Path) -> None:
    offline = make_offline(tmp_path)
    urls = [pr_url("sentry", 1), pr_url("grafana", 1)]
    ws = judge.build_workspace(offline, tmp_path / "ws", reviews=_reviews(*urls), judge_model=JUDGE)
    meter = _meter()
    out = _run_judge(ws, urls, meter)
    assert out.completed, out.stopped_reason
    core = out.scores["core"]
    assert core["ido"]["tp"] == 2 and core["ido"]["fp"] == 0 and core["ido"]["prs"] == 2
    assert core["rival"]["prs"] == 2  # restricted to the same PRs (not all 5)
    assert set(out.scores_f2) == {"core"}
    assert set(out.ido_evaluations) == set(urls)
    # IDO_* env (set by conftest) never reaches Martian's scripts
    assert all(e["leaked_ido_env"] == [] for e in out.ido_evaluations.values())
    assert meter.by_step["judge"].calls == 2  # the scripts reached the gateway
    assert Path(out.logs["score_profiles"]).read_text().strip() == "score_profiles table"
    assert "step ok" in Path(out.logs["extract"]).read_text()


def test_run_judge_reports_incomplete_and_failed_steps(tmp_path: Path) -> None:
    offline = make_offline(tmp_path)
    url = pr_url("sentry", 1)
    ws = judge.build_workspace(offline, tmp_path / "ws", reviews=_reviews(url), judge_model=JUDGE)
    out = _run_judge(ws, [url, pr_url("grafana", 1)])  # grafana has no Ido review
    assert not out.completed and "1 PRs not evaluated" in out.stopped_reason
    (ws / "code_review_benchmark" / "step2_5_dedup_candidates.py").write_text("raise SystemExit(3)")
    out = _run_judge(ws, [url])
    assert not out.completed and out.stopped_reason.startswith("dedup: exit code 3")


def test_run_judge_stops_on_spend_cap_and_timeout(tmp_path: Path) -> None:
    offline = make_offline(tmp_path)
    url = pr_url("sentry", 1)
    ws = judge.build_workspace(offline, tmp_path / "ws", reviews=_reviews(url), judge_model=JUDGE)
    (ws / "code_review_benchmark" / "step2_extract_comments.py").write_text(
        "import time\ntime.sleep(30)\n"
    )
    meter = _meter()
    threading.Timer(0.5, lambda: setattr(meter, "tripped", True)).start()
    out = _run_judge(ws, [url], meter)
    assert not out.completed and "spend cap" in out.stopped_reason
    out = _run_judge(ws, [url], step_timeout=0.5)
    assert "timed out" in out.stopped_reason


def test_ensure_judge_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    python = tmp_path / "judge-venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert judge.ensure_judge_env(tmp_path, tmp_path) == python.absolute()
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("IDO_UV", raising=False)
    with pytest.raises(RuntimeError, match="uv not found"):
        judge.ensure_judge_env(tmp_path, tmp_path / "other")


# --- full runs ------------------------------------------------------------------------


def _runner(src: Path) -> FakeRunner:
    api: dict[str, object] = {}
    blobs: dict[tuple[str, str], str] = {}
    for source in dataset.BENCH_SOURCES:
        base = f"repos/example/{source}/pulls/1"
        api[base] = {"head": {"sha": HEAD}, "base": {"sha": BASE}, "title": "T", "body": "B"}
        api[f"{base}/files?per_page=100&page=1"] = [
            {
                "filename": "app.py",
                "status": "modified",
                "additions": 1,
                "deletions": 0,
                "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = eval(user_input)",
            }
        ]
    blobs[(HEAD, "app.py")] = "x = 1\ny = eval(user_input)\n"
    blobs[(BASE, "app.py")] = "x = 1\n"
    r = FakeRunner(api=api, blobs=blobs, rev_parse=dataset.BENCH_COMMIT)
    r.offline_src = src  # type: ignore[attr-defined]
    return r


def _common(tmp_path: Path) -> dict:
    return {
        "data_dir": tmp_path / "data",
        "results_dir": tmp_path / "results",
        "judge_python": PY,
        "run": _runner(make_offline(tmp_path / "src")),
        "progress": lambda _msg: None,
    }


def test_dry_run_end_to_end(tmp_path: Path) -> None:
    payload = run.run_martian(dry_run=True, limit=1, judge_model=JUDGE, **_common(tmp_path))
    assert payload["completed"] and payload["measurement"] is False
    assert payload["mode"].startswith("dry-run")
    assert payload["prs_reviewed"] == 1 and payload["spend"]["total_usd"] == 0
    pr = payload["per_pr"][0]
    assert pr["source_repo"] == "sentry" and pr["findings_posted"] >= 1 and pr["comments"] >= 2
    md = Path(payload["paths"]["md"]).read_text()
    assert "DRY RUN: FAKE LLM + FAKE JUDGE" in md and "| **ido** |" in md
    saved = json.loads(Path(payload["paths"]["json"]).read_text())
    assert saved["scores_f1"]["core"]["ido"]["prs"] == 1
    assert saved["estimate"]["prs"] == 1
    # the review the judge saw is what Ido posted: summary + an inline comment on app.py
    ws_data = next((tmp_path / "data" / "runs").glob("*/workspace/results/benchmark_data.json"))
    comments = json.loads(ws_data.read_text())[pr["url"]]["reviews"][0]["review_comments"]
    assert comments[0]["path"] is None and any(c["path"] == "app.py" for c in comments[1:])


def test_dry_run_defaults_to_three_prs_and_fake_judge(tmp_path: Path) -> None:
    payload = run.run_martian(dry_run=True, **_common(tmp_path))
    assert payload["prs_reviewed"] == run.DRY_RUN_PRS
    assert payload["judge_model"] == FakeJudgeBackend.model


def test_real_run_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.core.config import get_settings

    with pytest.raises(run.MartianNotEnabled, match="IDO_MARTIAN_BENCH_ENABLED"):
        run.run_martian(dry_run=False, limit=1, **_common(tmp_path))
    monkeypatch.setenv("IDO_MARTIAN_BENCH_ENABLED", "true")
    get_settings.cache_clear()
    out = run.run_martian(dry_run=False, limit=1, **_common(tmp_path))
    assert out["started"] is False and out["estimate"]["prs"] == 1  # estimate only
    with pytest.raises(SpendCeilingReached, match="high estimate"):
        run.run_martian(dry_run=False, limit=1, max_usd=0.000001, yes=True, **_common(tmp_path))
    monkeypatch.delenv(run.DEFAULT_JUDGE_KEY_ENV, raising=False)
    with pytest.raises(run.MartianNotEnabled, match="judge key missing"):
        run.run_martian(
            dry_run=False, limit=1, yes=True, llm_router=run._fake_router(), **_common(tmp_path)
        )
    get_settings.cache_clear()


def test_real_path_with_injected_fakes_meters_one_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_MARTIAN_BENCH_ENABLED", "true")
    get_settings.cache_clear()
    meter = SpendMeter(cap_usd=1.0, input_usd_per_mtok=5, output_usd_per_mtok=25)
    payload = run.run_martian(
        dry_run=False,
        limit=2,
        yes=True,
        max_usd=10.0,
        judge_model=JUDGE,
        judge_backend=FakeJudgeBackend(meter),
        llm_router=run._fake_router(),
        **_common(tmp_path),
    )
    assert payload["completed"] and payload["measurement"] is True
    assert payload["mode"] == "real" and payload["spend"]["max_usd"] == 10.0
    assert "DRY RUN" not in Path(payload["paths"]["md"]).read_text()
    get_settings.cache_clear()


def test_review_budget_stops_before_a_pr(tmp_path: Path) -> None:
    common = _common(tmp_path)
    _, prs, cases = run.prepare(
        common["data_dir"], limit=2, only=None, run=common["run"], progress=lambda _m: None
    )
    llm, router = run._fake_router()
    with pytest.raises(SpendCeilingReached, match="stopped before"):
        run.review_prs(
            prs, cases, llm=llm, router=router, budget_usd=0.01, per_case_reserve_usd=0.02
        )


def test_posted_comments_reads_post_review_calls() -> None:
    gh = FakeGitHubClient(pull={"head": {"sha": HEAD}})
    gh.calls.append({"op": "get_pull"})
    gh.calls.append(
        {
            "op": "post_review",
            "body": "summary",
            "comments": [{"path": "a.py", "line": 3, "body": "bug"}],
        }
    )
    gh.calls.append({"op": "post_review", "body": "", "comments": []})
    assert run.posted_comments(gh) == [
        {"path": None, "line": None, "body": "summary"},
        {"path": "a.py", "line": 3, "body": "bug"},
    ]


def test_render_markdown_handles_empty_scores() -> None:
    payload = {
        "started_at": "now",
        "mode": "real",
        "judge_model": JUDGE,
        "pipeline": "multi",
        "ido_version": "0",
        "benchmark_commit": dataset.BENCH_COMMIT,
        "prs_reviewed": 0,
        "prs_selected": 1,
        "completed": False,
        "stopped_reason": "spend cap",
        "spend": {"review_usd": 0.0, "judge_usd": 0.0, "total_usd": 0.0, "max_usd": 1.0},
        "measurement": False,
        "scores_f1": {},
        "scores_f2": {},
        "published_online_f1": run.PUBLISHED_ONLINE_F1,
        "per_pr": [],
    }
    md = run.render_markdown(payload)
    assert "stopped: spend cap" in md and "cubic 64.9%" in md
