"""Read-only benchmark results for the dashboard's Benchmark / Metrics view.

GET /api/eval/bench/latest  -> eval/results/bench/latest.json (measured results only)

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

router = APIRouter(prefix="/api/eval/bench", tags=["benchmark"])


@router.get("/latest")
def bench_latest() -> JSONResponse:
    path = Path(get_settings().bench_results_dir) / "latest.json"
    if not path.is_file():
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "no_results", "message": "no benchmark has been run yet"}},
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "unreadable_results", "message": "results file unreadable"}},
        )
    return JSONResponse(content=data, headers={"Cache-Control": "public, max-age=60"})
