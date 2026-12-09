"""The Trust page's static benchmark block must match the committed result files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "IDO-FE" / "src" / "trustBenchmarks.json"


def _walk(doc: Any, path: list[Any]) -> Any:
    for step in path:
        if isinstance(step, dict):
            matches = [x for x in doc if all(x.get(k) == v for k, v in step.items())]
            assert len(matches) == 1, f"{step} matches {len(matches)} items"
            doc = matches[0]
        else:
            doc = doc[step]
    return doc


def test_every_number_matches_its_source_file() -> None:
    data = json.loads(DATA.read_text())
    checked = 0
    for block in data["blocks"]:
        source = json.loads((ROOT / block["source"]).read_text())
        assert (ROOT / block["report"]).is_file(), block["report"]
        for row in block["rows"]:
            measured = _walk(source, row["path"])
            for metric, value in row["values"].items():
                assert metric in data["metrics"], metric
                assert measured[metric] == value, (block["id"], row["name"], metric)
                checked += 1
    assert checked >= 15


def test_martian_is_pending_until_a_real_result_exists() -> None:
    data = json.loads(DATA.read_text())
    martian = data["martian"]
    assert (ROOT / martian["doc"]).is_file()
    real = sorted(ROOT.glob(martian["resultGlob"]))
    if real:
        assert martian["status"] == "measured", f"real Martian result {real[-1]}: show it"
        assert "source" in martian and (ROOT / martian["source"]).is_file()
    else:
        assert martian["status"] == "pending"
        assert "values" not in martian  # no number without a source
