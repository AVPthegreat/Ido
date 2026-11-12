"""Benchmark (spec BR-010): dataset integrity, metrics, runner, reports, API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from ido.bench.metrics import CaseResult, aggregate, match, score_case
from ido.bench.runner import BASE_SHA, HEAD_SHA, load_bench, run_bench

ROOT = Path(__file__).parents[2]
DATASET = ROOT / "eval" / "datasets" / "bench_v1"


# --- dataset -------------------------------------------------------------------


def test_dataset_size_splits_and_groups() -> None:
    cases = load_bench(DATASET)
    assert 30 <= len(cases) <= 50
    ids = [c.case_id for c in cases]
    assert len(ids) == len(set(ids))
    tuning = {c.case_id for c in cases if c.split == "tuning"}
    heldout = {c.case_id for c in cases if c.split == "heldout"}
    assert tuning and heldout and not tuning & heldout and len(tuning | heldout) == len(cases)
    groups = {c.group for c in cases}
    assert {"security", "logic", "quality", "clean"} <= groups
    for c in cases:
        assert bool(c.ground_truth) == (c.group != "clean"), c.case_id
    # held-out keeps every area
    assert {c.group for c in cases if c.split == "heldout"} >= {"security", "logic", "clean"}


def test_ground_truth_sits_on_changed_hunks_and_matches_head_files() -> None:
    from ido.review.diffmodel import parse_files

    for c in load_bench(DATASET):
        diffs = {fd.new_path: fd for fd in parse_files(c.files)}
        for gt in c.ground_truth:
            fd = diffs[gt["file_path"]]
            assert fd.is_new_side_range(gt["line_start"], gt["line_end"]), (c.case_id, gt)
            assert gt["category"] in {"security", "correctness", "concurrency", "performance"}
            line = c.head_files[gt["file_path"]].splitlines()[gt["line_start"] - 1]
            assert line.strip(), (c.case_id, gt)  # never a blank line


def test_generator_reproduces_committed_dataset() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from build_bench_v1 import build
    finally:
        sys.path.pop(0)
    for built in build():
        on_disk = json.loads((DATASET / "cases" / f"{built['case_id']}.json").read_text())
        assert built == on_disk, built["case_id"]


# --- metrics -------------------------------------------------------------------


def _f(path: str, line: int, end: int | None = None, evidence: list[str] | None = None) -> dict:
    return {
        "file_path": path,
        "line_start": line,
        "line_end": end or line,
        "agent": "a",
        "evidence": evidence or [],
    }


def test_match_is_within_two_lines_and_one_to_one() -> None:
    bugs = [{"file_path": "a.py", "line_start": 10}, {"file_path": "a.py", "line_start": 11}]
    assert match(bugs, [_f("a.py", 12)]) == [(1, 0)]  # nearest bug wins
    assert match(bugs, [_f("a.py", 13), _f("b.py", 10)]) == [(1, 0)]
    assert match(bugs, [_f("a.py", 14)]) == []  # 3+ lines away is a miss AND an FP
    assert match(bugs, [_f("a.py", 1, 20)]) == [(0, 0)]  # ranges cover


PATCH = "@@ -1,2 +1,3 @@\n a = 1\n+b = eval(x)\n c = 3\n"


def test_aggregate_definitions() -> None:
    files = [{"filename": "a.py", "status": "modified", "patch": PATCH}]
    buggy = score_case(
        CaseResult(
            "c1",
            "heldout",
            "security",
            [{"file_path": "a.py", "line_start": 2, "category": "security"}],
            [_f("a.py", 2, evidence=["b = eval(x)"]), _f("a.py", 40, evidence=["invented"])],
            100.0,
            0.01,
        ),
        files,
    )
    clean_flagged = score_case(
        CaseResult("c2", "heldout", "clean", [], [_f("a.py", 2)], 50.0, 0.01), files
    )
    clean_quiet = score_case(CaseResult("c3", "tuning", "clean", [], [], 10.0, 0.01), files)
    agg = aggregate([buggy, clean_flagged, clean_quiet])
    assert (agg["tp"], agg["fp"], agg["fn"]) == (1, 2, 0)
    assert agg["precision"] == pytest.approx(1 / 3, abs=1e-3)
    assert agg["recall"] == 1.0
    assert agg["f1"] == pytest.approx(0.5)
    assert agg["fpr_clean_prs"] == 0.5
    assert agg["line_grounding"] == pytest.approx(2 / 3, abs=1e-3)  # line 40 is off-diff
    assert agg["evidence_grounding"] == 0.5
    assert agg["cost_usd_per_review"] == pytest.approx(0.01)
    assert agg["targets"]["f1"]["met"] is False
    assert agg["targets"]["fpr_clean_prs"]["met"] is False


def test_unknown_cost_is_never_reported_as_zero() -> None:
    r = CaseResult("c", "tuning", "clean", [], [], 1.0, None)
    assert aggregate([score_case(r, [])])["cost_usd_per_review"] is None


# --- runner + reports ------------------------------------------------------------


def test_fake_run_writes_labelled_reports_and_never_touches_latest_for_llm(tmp_path) -> None:
    out = run_bench(
        dataset_dir=DATASET,
        configs=["static", "single", "multi", "multi-mcp"],
        llm_mode="fake",
        limit=8,
        results_dir=tmp_path,
    )
    assert set(out["configs"]) == {"static", "single", "multi", "multi-mcp"}
    for name, c in out["configs"].items():
        assert c["overall"]["errors"] == 0, (name, [r["error"] for r in c["cases"]])
        assert c["overall"]["cases"] == 8
    assert out["configs"]["static"]["measurement"] is True
    assert out["configs"]["single"]["measurement"] is False
    # the multi pipeline really ran its specialists (per-agent attribution works)
    agents = set(out["configs"]["multi"]["by_agent"])
    assert agents and all(a.startswith("specialist:") for a in agents)
    md = Path(out["paths"]["markdown"]).read_text()
    assert "FAKE PROVIDER: plumbing check, not a measurement" in md
    assert "-FAKE" in out["paths"]["json"]
    assert Path(out["paths"]["chart"]).read_text().startswith("<svg")
    latest = json.loads((tmp_path / "latest.json").read_text())
    assert list(latest["configs"]) == ["static"]


def _openai_transport(model: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["model"] == model
        content = {"findings": [], "summary": "ok"}
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200},
            },
        )

    return httpx.MockTransport(handler)


def test_real_provider_path_end_to_end_with_mocked_http(tmp_path) -> None:
    """`--llm real` minus the network: the real OpenAI-compatible client, real
    pricing, measurement=True, latest.json updated."""
    from ido.llm.client import OpenAICompatibleClient

    def factory() -> OpenAICompatibleClient:
        return OpenAICompatibleClient(
            api_key="not-a-key",
            base_url="https://llm.invalid/v1",
            model="claude-sonnet-5-5",
            cache=False,
            http=httpx.Client(transport=_openai_transport("claude-sonnet-5-5")),
        )

    out = run_bench(
        dataset_dir=DATASET,
        configs=["single"],
        llm_mode="real",
        limit=3,
        results_dir=tmp_path,
        llm_factory=factory,
    )
    single = out["configs"]["single"]
    assert single["provider"] == "real" and single["measurement"] is True
    # 1000 in + 200 out at $2/$10 per MTok = $0.004 per reviewer call
    assert single["overall"]["cost_usd_per_review"] == pytest.approx(0.004)
    assert "-measured" in out["paths"]["json"]
    latest = json.loads((tmp_path / "latest.json").read_text())
    assert latest["configs"]["single"]["model"] == "claude-sonnet-5-5"


def test_unknown_config_rejected(tmp_path) -> None:
    with pytest.raises(ValueError):
        run_bench(dataset_dir=DATASET, configs=["nope"], llm_mode="fake", results_dir=tmp_path)


# --- PR-Agent baseline ------------------------------------------------------------


def test_pragent_materialized_repo_has_the_case_diff(tmp_path) -> None:
    from ido.bench.pragent import issues_to_posted, materialize

    case = next(c for c in load_bench(DATASET) if c.case_id == "multi_bulk_import")
    repo = materialize(case, tmp_path)
    names = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "main...case"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert sorted(names) == ["admin/bulk.py", "admin/sql.py"]
    branch = subprocess.run(
        ["git", "-C", str(repo), "branch", "--show-current"], capture_output=True, text=True
    ).stdout.strip()
    assert branch == "case"
    posted = issues_to_posted([{"file": "admin/sql.py", "start_line": 6, "end_line": 6}])
    assert posted[0]["agent"] == "pr-agent" and posted[0]["line_start"] == 6


def test_pragent_requires_its_own_venv(monkeypatch) -> None:
    from ido.bench.pragent import run_pragent_cases

    monkeypatch.delenv("IDO_PRAGENT_PYTHON", raising=False)
    with pytest.raises(RuntimeError, match="own virtualenv"):
        run_pragent_cases(load_bench(DATASET)[:1], python=None, fake=True)


@pytest.mark.skipif(
    not os.environ.get("IDO_PRAGENT_PYTHON"), reason="PR-Agent venv not set (IDO_PRAGENT_PYTHON)"
)
def test_pragent_driver_with_fake_handler(tmp_path) -> None:
    """Real PR-Agent 0.49 code path (git provider, prompt, YAML parse), scripted model."""
    out = run_bench(
        dataset_dir=DATASET, configs=["pragent"], llm_mode="fake", limit=2, results_dir=tmp_path
    )
    c = out["configs"]["pragent"]
    assert c["overall"]["errors"] == 0, [r["error"] for r in c["cases"]]
    assert c["overall"]["posted"] >= 2 and c["measurement"] is False


# --- API ----------------------------------------------------------------------------


def test_bench_latest_endpoint(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from ido.api.app import create_app
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_BENCH_RESULTS_DIR", str(tmp_path))
    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/api/eval/bench/latest").status_code == 404
    run_bench(
        dataset_dir=DATASET, configs=["static"], llm_mode="fake", limit=5, results_dir=tmp_path
    )
    resp = client.get("/api/eval/bench/latest")
    assert resp.status_code == 200
    assert resp.json()["configs"]["static"]["cases"] == 5


def test_fake_github_serves_base_and_head_files() -> None:
    from ido.bench.runner import fake_github

    case = next(c for c in load_bench(DATASET) if c.case_id == "logic_none_user_email")
    gh = fake_github(case)
    head = gh.get_file_contents("x/y", "crm/contacts.py", ref=HEAD_SHA)
    base = gh.get_file_contents("x/y", "crm/contacts.py", ref=BASE_SHA)
    assert "if user is None" in base and "if user is None" not in head
