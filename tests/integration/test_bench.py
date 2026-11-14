"""Benchmark (spec BR-010): dataset integrity, metrics, runner, reports, API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ido.bench.metrics import CaseResult, aggregate, match, score_case
from ido.bench.runner import BASE_SHA, HEAD_SHA, load_bench, run_bench
from tests.static_support import requires_semgrep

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


SUBSET = [
    "clean_go_defer_close",
    "clean_param_sql_filter",
    "clean_subprocess_list_args",
    "clean_yaml_safe_load_defaults",
    "multi_bulk_import",
    "logic_mutable_default_tags",
    "logic_swallowed_payment_error",
    "sec_hardcoded_cloud_key",
]


def _subset(tmp_path: Path) -> Path:
    """8 cases (4 clean, 4 with bugs the fake provider's signals can see)."""
    d = tmp_path / "subset" / "cases"
    d.mkdir(parents=True)
    for name in SUBSET:
        (d / f"{name}.json").write_text((DATASET / "cases" / f"{name}.json").read_text())
    return d.parent


def test_fake_run_writes_labelled_reports_and_never_touches_latest_for_llm(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ido.core.config import get_settings

    # LLM plumbing only: the static stage is covered by the `static` config tests
    monkeypatch.setenv("IDO_STATIC_ENABLED", "false")
    get_settings.cache_clear()
    out = run_bench(
        dataset_dir=_subset(tmp_path),
        configs=["signals", "single", "multi", "multi-mcp"],
        llm_mode="fake",
        results_dir=tmp_path / "out",
    )
    assert set(out["configs"]) == {"signals", "single", "multi", "multi-mcp"}
    for name, c in out["configs"].items():
        assert c["overall"]["errors"] == 0, (name, [r["error"] for r in c["cases"]])
        assert c["overall"]["cases"] == 8
    assert out["configs"]["signals"]["measurement"] is True
    assert out["configs"]["single"]["measurement"] is False
    # the multi pipeline really ran its specialists (per-agent attribution works)
    agents = set(out["configs"]["multi"]["by_agent"])
    assert agents and all(a.startswith("specialist:") for a in agents)
    # diagnosis data: raw drafts with their stage, and not-posted findings with a reason
    multi_cases = out["configs"]["multi"]["cases"]
    assert all("drafts" in c and "dropped" in c for c in multi_cases)
    drafts = [d for c in multi_cases for d in c["drafts"]]
    assert drafts and all(d["stage"].startswith("specialist:") for d in drafts)
    for c in multi_cases:
        for d in c["dropped"]:
            assert d["reason"] and isinstance(d["confidence"], float)
    json.dumps(out["configs"])  # the report must serialise (Decimal confidences once broke it)
    md = Path(out["paths"]["markdown"]).read_text()
    assert "FAKE PROVIDER: plumbing check, not a measurement" in md
    assert "-FAKE" in out["paths"]["json"]
    assert Path(out["paths"]["chart"]).read_text().startswith("<svg")
    latest = json.loads((tmp_path / "out" / "latest.json").read_text())
    assert list(latest["configs"]) == ["signals"]


def _completion_stub(seen_models: list[str]):
    """A litellm.completion stand-in: a real ModelResponse with fixed usage."""
    import litellm

    def completion(**kwargs):
        seen_models.append(kwargs["model"])
        content = {"findings": [], "summary": "ok"}
        if "TriageAgent" in kwargs["messages"][0]["content"]:
            content = {"pr_type": "code", "run_specialists": ["security", "correctness"]}
        return litellm.ModelResponse(
            model=kwargs["model"],
            choices=[{"message": {"role": "assistant", "content": json.dumps(content)}}],
            usage={"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200},
        )

    return completion


def test_real_provider_path_end_to_end_with_mocked_http(tmp_path) -> None:
    """`--llm real` minus the network: the real LiteLLM client, real pricing,
    measurement=True, latest.json updated."""
    from ido.llm.client import LiteLLMClient

    seen: list[str] = []

    def factory() -> LiteLLMClient:
        return LiteLLMClient(
            api_key="not-a-key",
            model="claude-sonnet-5-5",
            cache=False,
            completion=_completion_stub(seen),
            sleep=lambda _s: None,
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


def test_real_run_uses_per_agent_routing(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--llm real` builds the worker's router (TR-005): the security agent and
    the others run on their own models, and the report names the routing."""
    from ido.core.config import get_settings
    from ido.llm.client import LiteLLMClient

    seen: list[str] = []
    stub = _completion_stub(seen)
    monkeypatch.setenv("IDO_LLM_API_KEY", "not-a-key")
    get_settings.cache_clear()
    monkeypatch.setattr(LiteLLMClient, "_call_completion", lambda self, **kw: stub(**kw))
    out = run_bench(
        dataset_dir=DATASET, configs=["multi"], llm_mode="real", limit=2, results_dir=tmp_path
    )
    multi = out["configs"]["multi"]
    assert multi["routing"]["security"] == "anthropic/claude-sonnet-5-5"
    assert multi["routing"]["triage"] == "anthropic/claude-haiku-5-5"
    assert {"anthropic/claude-sonnet-5-5", "anthropic/claude-haiku-5-5"} <= set(seen)
    assert multi["overall"]["errors"] == 0


def test_real_run_stops_at_the_spend_ceiling(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.bench.runner import SpendCeilingReached
    from ido.core.config import get_settings
    from ido.llm.client import LiteLLMClient

    stub = _completion_stub([])
    monkeypatch.setenv("IDO_LLM_API_KEY", "not-a-key")
    get_settings.cache_clear()
    monkeypatch.setattr(LiteLLMClient, "_call_completion", lambda self, **kw: stub(**kw))
    with pytest.raises(SpendCeilingReached):
        run_bench(
            dataset_dir=DATASET,
            configs=["single"],
            llm_mode="real",
            limit=5,
            results_dir=tmp_path,
            max_usd=0.0001,
        )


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
        dataset_dir=DATASET, configs=["signals"], llm_mode="fake", limit=5, results_dir=tmp_path
    )
    resp = client.get("/api/eval/bench/latest")
    assert resp.status_code == 200
    assert resp.json()["configs"]["signals"]["cases"] == 5


def test_fake_github_serves_base_and_head_files() -> None:
    from ido.bench.runner import fake_github

    case = next(c for c in load_bench(DATASET) if c.case_id == "logic_none_user_email")
    gh = fake_github(case)
    head = gh.get_file_contents("x/y", "crm/contacts.py", ref=HEAD_SHA)
    base = gh.get_file_contents("x/y", "crm/contacts.py", ref=BASE_SHA)
    assert "if user is None" in base and "if user is None" not in head


@requires_semgrep
def test_static_config_runs_semgrep_through_the_pipeline(tmp_path) -> None:
    """`static` = the real pipeline in static-only mode (Semgrep), no LLM."""
    cases = [c.case_id for c in load_bench(DATASET)]
    out = run_bench(dataset_dir=DATASET, configs=["static"], llm_mode="fake", results_dir=tmp_path)
    static = out["configs"]["static"]
    assert static["measurement"] is True and static["overall"]["errors"] == 0
    assert static["overall"]["cases"] == len(cases)
    by_case = {c["case_id"]: c for c in static["cases"]}
    # the parameterised %s query is the bait: no comment on it
    assert by_case["clean_param_sql_filter"]["fp"] == 0
    assert any(
        p["agent"].startswith("static:semgrep") for c in static["cases"] for p in c["posted"]
    )


def test_static_config_without_semgrep_is_an_error_not_a_zero(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IDO_SEMGREP_BIN", "/nonexistent/semgrep")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    out = run_bench(
        dataset_dir=DATASET, configs=["static"], llm_mode="fake", limit=2, results_dir=tmp_path
    )
    assert out["configs"]["static"]["overall"]["errors"] == 2


def test_real_summary_endpoint_serves_headline_numbers(tmp_path, monkeypatch) -> None:
    import json

    from fastapi.testclient import TestClient

    from ido.api.app import create_app
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_REAL_RESULTS_DIR", str(tmp_path))
    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/api/eval/real/summary").status_code == 404
    (tmp_path / "summary.json").write_text("{not json", encoding="utf-8")
    assert client.get("/api/eval/real/summary").status_code == 503
    summary = {
        "dataset": "real_v1",
        "runs": [
            {
                "label": "multi",
                "config": "multi",
                "what": "full pipeline",
                "model": "m",
                "routing": {"judge": "m"},
                "overall": {"cases": 87, "f1": 0.7706, "fpr_clean_prs": 0.1481, "fn": 18},
                "splits": {"heldout": {"cases": 51}},
                "by_project": {"django": {}},
            }
        ],
    }
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    body = client.get("/api/eval/real/summary").json()
    assert body["dataset"] == "real_v1"
    run = body["runs"][0]
    assert run["label"] == "multi" and run["overall"]["f1"] == 0.7706
    assert run["overall"]["fpr_clean_prs"] == 0.1481
    # the big breakdowns stay in the report, not in the dashboard payload
    assert "splits" not in run and "by_project" not in run and "fn" not in run["overall"]
    get_settings.cache_clear()


def test_real_summary_in_repo_is_served_trimmed(monkeypatch) -> None:
    from pathlib import Path

    from fastapi.testclient import TestClient

    from ido.api.app import create_app
    from ido.core.config import get_settings

    repo_results = Path(__file__).resolve().parents[2] / "eval" / "results" / "real"
    monkeypatch.setenv("IDO_REAL_RESULTS_DIR", str(repo_results))
    get_settings.cache_clear()

    body = TestClient(create_app()).get("/api/eval/real/summary").json()
    labels = [r["label"] for r in body["runs"]]
    assert "multi" in labels and "PR-Agent" in labels
    assert all(r["overall"]["cases"] == 87 for r in body["runs"])
    get_settings.cache_clear()
