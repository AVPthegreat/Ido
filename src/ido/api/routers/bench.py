"""Read-only benchmark results for the dashboard's Benchmark / Metrics view.

GET /api/eval/bench/latest   -> eval/results/bench/latest.json (measured results only)
GET /api/eval/real/summary   -> eval/results/real/summary.json, trimmed to the headline
                                numbers per run (the real-world benchmark, real_v1)

Public and read-only on purpose: it holds aggregate metrics over a public,
hand-built dataset, no repository or user data, so the static dashboard can
read it without an admin token in the browser.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ido.core.config import get_settings

router = APIRouter(prefix="/api/eval", tags=["benchmark"])

# What the dashboard needs from each real_v1 run. summary.json also holds per-split,
# per-project and per-agent breakdowns (about 200 KB); those stay in the report.
_REAL_RUN_KEYS = ("label", "config", "what", "model", "variant")
_REAL_OVERALL_KEYS = (
    "cases",
    "errors",
    "bugs",
    "clean_prs",
    "posted",
    "tp",
    "fp",
    "precision",
    "recall",
    "f1",
    "fpr_clean_prs",
    "line_grounding",
    "latency_ms_p50",
    "cost_usd_per_review",
)


def _read_json(path: Path, missing: str) -> JSONResponse | dict:
    if not path.is_file():
        return JSONResponse(
            status_code=404, content={"error": {"code": "no_results", "message": missing}}
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "unreadable_results", "message": "results file unreadable"}},
        )
    if not isinstance(data, dict):
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "unreadable_results", "message": "results file unreadable"}},
        )
    return data


@router.get("/bench/latest")
def bench_latest() -> JSONResponse:
    data = _read_json(
        Path(get_settings().bench_results_dir) / "latest.json", "no benchmark has been run yet"
    )
    if isinstance(data, JSONResponse):
        return data
    return JSONResponse(content=data, headers={"Cache-Control": "public, max-age=60"})


@router.get("/real/summary")
def real_summary() -> JSONResponse:
    data = _read_json(
        Path(get_settings().real_results_dir) / "summary.json",
        "no real-world benchmark has been run yet",
    )
    if isinstance(data, JSONResponse):
        return data
    runs = []
    for run in data.get("runs") or []:
        if not isinstance(run, dict):
            continue
        overall = run.get("overall") or {}
        out = {k: run.get(k) for k in _REAL_RUN_KEYS}
        out["overall"] = {k: overall.get(k) for k in _REAL_OVERALL_KEYS}
        runs.append(out)
    return JSONResponse(
        content={"dataset": data.get("dataset"), "runs": runs},
        headers={"Cache-Control": "public, max-age=60"},
    )
