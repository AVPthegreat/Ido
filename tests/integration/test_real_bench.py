"""real_v1 (real-world PRs): dataset integrity and the metric extensions it needs."""

from __future__ import annotations

import json
from pathlib import Path

from ido.bench.metrics import CaseResult, breakdown_by, cost_by_stage, match
from ido.bench.runner import load_bench
from ido.review.diffmodel import parse_files

ROOT = Path(__file__).parents[2]
DATASET = ROOT / "eval" / "datasets" / "real_v1"


def test_real_dataset_size_groups_and_splits() -> None:
    cases = load_bench(DATASET)
    assert 60 <= len(cases) <= 100
    ids = [c.case_id for c in cases]
    assert len(ids) == len(set(ids))
    assert {c.group for c in cases} == {"security", "logic", "quality", "clean"}
    assert {c.language for c in cases} >= {"python", "javascript", "typescript"}
    for c in cases:
        assert bool(c.ground_truth) == (c.group != "clean"), c.case_id
    for split in ("tuning", "heldout"):
        assert {c.group for c in cases if c.split == split} >= {"security", "clean"}
    manifest = json.loads((DATASET / "manifest.json").read_text())
    assert manifest["cases"] == len(cases)
    assert sorted(manifest["splits"]["tuning"] + manifest["splits"]["heldout"]) == sorted(ids)


def test_real_cases_have_provenance_and_neutral_titles() -> None:
    sources = (DATASET / "SOURCES.md").read_text()
    for path in sorted((DATASET / "cases").glob("*.json")):
        raw = json.loads(path.read_text())
        src = raw["source"]
        assert src["commit_url"].startswith("https://github.com/"), path.name
        assert src["license"], path.name
        assert raw["case_id"] in sources
        # the title never hints at the bug or at "clean"
        assert raw["pr_title"].startswith("Update "), path.name
        assert raw["pr_description"] == ""
        if raw["ground_truth"]:
            assert src["kind"] == "reversed-fix" and src["advisory"].startswith("GHSA-")
        assert "sk-ant" not in path.read_text()


def test_real_labels_sit_on_changed_hunks_of_the_head_files() -> None:
    for c in load_bench(DATASET):
        diffs = {fd.new_path: fd for fd in parse_files(c.files)}
        for path, text in c.head_files.items():
            assert path in diffs, (c.case_id, path)
            assert text, (c.case_id, path)
        for gt in c.ground_truth:
            assert gt["category"] in {"security", "correctness", "performance"}
            for loc in gt["locations"]:
                fd = diffs[loc["file_path"]]
                assert fd.is_new_side_range(loc["line_start"], loc["line_end"]), (c.case_id, loc)
            first = gt["locations"][0]
            assert (gt["file_path"], gt["line_start"]) == (first["file_path"], first["line_start"])


def test_match_uses_bug_ranges_and_any_location() -> None:
    bug = {
        "file_path": "a.py",
        "line_start": 10,
        "line_end": 14,
        "locations": [
            {"file_path": "a.py", "line_start": 10, "line_end": 14},
            {"file_path": "b.py", "line_start": 50, "line_end": 50},
        ],
    }
    near_end = {"file_path": "a.py", "line_start": 16, "line_end": 16}
    other_loc = {"file_path": "b.py", "line_start": 52, "line_end": 52}
    far = {"file_path": "a.py", "line_start": 17, "line_end": 17}
    assert match([bug], [near_end]) == [(0, 0)]
    assert match([bug], [other_loc]) == [(0, 0)]
    assert match([bug], [far]) == []
    # still one bug: two comments on two of its locations give ONE match
    assert match([bug], [near_end, other_loc]) == [(0, 0)]
    # a bug without `locations` behaves as before (point at line_start)
    plain = {"file_path": "a.py", "line_start": 10, "line_end": 10}
    assert match([plain], [{"file_path": "a.py", "line_start": 12, "line_end": 12}]) == [(0, 0)]
    assert match([plain], [{"file_path": "a.py", "line_start": 13, "line_end": 13}]) == []


def _result(
    case_id: str, bugs: int, posted: int, tp: int, stages: dict | None = None
) -> CaseResult:
    r = CaseResult(
        case_id=case_id,
        split="heldout",
        group="security" if bugs else "clean",
        bugs=[{"file_path": "x", "line_start": i, "category": "security"} for i in range(bugs)],
        posted=[{"file_path": "x", "line_start": 100 + i} for i in range(posted)],
        latency_ms=1.0,
        cost_usd=0.01,
        stages=stages or {},
    )
    r.matches = [(i, i) for i in range(tp)]
    return r


def test_breakdown_by_key_and_cost_by_stage() -> None:
    results = [
        _result("py_1", 1, 1, 1, {"reviewer": _stage(1, 0.02)}),
        _result("py_2", 0, 2, 0, {"reviewer": _stage(1, 0.02), "verifier": _stage(1, 0.06)}),
        _result("js_1", 1, 0, 0),
    ]
    rows = breakdown_by(results, {"py_1": "python", "py_2": "python", "js_1": "javascript"})
    assert rows["python"] == {
        "cases": 2,
        "bugs": 1,
        "caught": 1,
        "posted": 3,
        "fp": 2,
        "clean_prs": 1,
        "flagged": 1,
        "recall": 1.0,
        "precision": 0.3333,
        "fpr_clean_prs": 1.0,
    }
    assert rows["javascript"]["recall"] == 0.0 and rows["javascript"]["precision"] is None
    stages = cost_by_stage(results)
    assert stages["reviewer"]["calls"] == 2 and stages["reviewer"]["cost_usd"] == 0.04
    assert stages["verifier"]["share"] == 0.6


def _stage(calls: int, usd: float) -> dict:
    return {"calls": calls, "prompt_tokens": 100, "completion_tokens": 10, "cost_usd": usd}
