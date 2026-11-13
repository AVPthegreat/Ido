"""real_v2 (real-world PRs, 7 languages): dataset integrity and the analysis helpers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from ido.bench.runner import load_bench
from ido.review.diffmodel import parse_files

ROOT = Path(__file__).parents[2]
DATASET = ROOT / "eval" / "datasets" / "real_v2"
V1 = ROOT / "eval" / "datasets" / "real_v1"
GROUPS = {"security", "logic", "concurrency", "resource", "error-handling", "quality"}


def _analysis():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "real_v2_analysis", ROOT / "scripts" / "real_v2_analysis.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_v2_size_mix_and_splits() -> None:
    cases = load_bench(DATASET)
    assert 250 <= len(cases) <= 450
    ids = [c.case_id for c in cases]
    assert len(ids) == len(set(ids))
    groups = {c.group for c in cases}
    assert "clean" in groups and groups - {"clean"} <= GROUPS
    buggy = sum(1 for c in cases if c.group != "clean")
    assert 0.65 <= buggy / len(cases) <= 0.85
    langs = {c.language for c in cases}
    assert langs >= {"python", "javascript", "typescript", "go", "java", "php", "ruby"}
    for c in cases:
        assert bool(c.ground_truth) == (c.group != "clean"), c.case_id
    manifest = json.loads((DATASET / "manifest.json").read_text())
    assert manifest["cases"] == len(cases)
    assert sorted(manifest["splits"]["tuning"] + manifest["splits"]["heldout"]) == sorted(ids)


def test_real_v1_is_an_identical_subset() -> None:
    manifest = json.loads((DATASET / "manifest.json").read_text())
    v1_files = sorted((V1 / "cases").glob("*.json"))
    assert sorted(p.stem for p in v1_files) == manifest["from_real_v1"]
    for p in v1_files:
        assert (DATASET / "cases" / p.name).read_bytes() == p.read_bytes(), p.name


def test_real_v2_provenance_neutral_titles_and_labels() -> None:
    sources = (DATASET / "SOURCES.md").read_text()
    for path in sorted((DATASET / "cases").glob("*.json")):
        text = path.read_text()
        assert "sk-ant" not in text
        raw = json.loads(text)
        src = raw["source"]
        assert src["commit_url"].startswith("https://github.com/"), path.name
        assert src["license"], path.name
        assert raw["case_id"] in sources
        assert raw["pr_title"].startswith("Update ") and raw["pr_description"] == ""
        if raw["ground_truth"]:
            assert src["kind"] == "reversed-fix"
            assert (src["advisory"] or "").startswith("GHSA-") or src.get(
                "bugfix_pr", ""
            ).startswith("https://github.com/"), path.name
    for c in load_bench(DATASET):
        diffs = {fd.new_path: fd for fd in parse_files(c.files)}
        for gt in c.ground_truth:
            for loc in gt["locations"]:
                fd = diffs[loc["file_path"]]
                assert fd.is_new_side_range(loc["line_start"], loc["line_end"]), (c.case_id, loc)


def test_analysis_tally_bootstrap_and_frontier() -> None:
    a = _analysis()
    cases = [
        {"case_id": "a", "bugs": 1, "tp": 1, "fp": 0},
        {"case_id": "b", "bugs": 1, "tp": 0, "fp": 1},
        {"case_id": "c", "bugs": 0, "tp": 0, "fp": 1},
        {"case_id": "d", "bugs": 0, "tp": 0, "fp": 0},
    ]
    t = a.tally(cases)
    assert (t["bugs"], t["caught"], t["posted"]) == (2, 1, 3)
    assert t["recall"] == 0.5 and abs(t["precision"] - 1 / 3) < 1e-9
    assert t["fpr_clean_prs"] == 0.5
    ci = a.bootstrap(cases, n=200)
    lo, hi = ci["recall"]
    assert 0.0 <= lo <= 0.5 <= hi <= 1.0
    rows = [
        {"label": "cheap", "overall": {"cost_usd_per_review": 0.001, "f1": 0.7}},
        {"label": "dear-better", "overall": {"cost_usd_per_review": 0.01, "f1": 0.8}},
        {"label": "dear-worse", "overall": {"cost_usd_per_review": 0.02, "f1": 0.6}},
    ]
    assert a.frontier(rows) == ["cheap", "dear-better"]
