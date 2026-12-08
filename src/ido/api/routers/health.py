"""Liveness and readiness endpoints.

/healthz answers "is the process alive" (no I/O).
/readyz answers "are dependencies reachable" (Postgres, Redis) and returns
503 when any check fails, so orchestrators can act on it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ido.api.deps import ComponentHealth, db_readiness, redis_readiness

router = APIRouter()


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(
    db: ComponentHealth = Depends(db_readiness),
    cache: ComponentHealth = Depends(redis_readiness),
) -> JSONResponse:
    checks = [db, cache]
    all_ok = all(check.ok for check in checks)
    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={
            "status": "ok" if all_ok else "degraded",
            "checks": {
                check.name: "ok" if check.ok else f"down: {check.detail}" for check in checks
            },
            # informational, never fails readiness: without a key reviews go
            # dead with a configuration error (and `ido demo` still works)
            "info": _llm_info(),
            # informational too: things that will not work as configured
            "warnings": _warnings(),
        },
    )


def _warnings() -> list[str]:
    from ido.core.config import get_settings
    from ido.proof.jobs import proof_worker_warning
    from ido.proof.stage import proof_sandbox_warning

    settings = get_settings()
    return [w for w in (proof_worker_warning(settings), proof_sandbox_warning(settings)) if w]


def _llm_info() -> dict[str, str]:
    from ido.core.config import get_settings

    settings = get_settings()
    configured = bool(settings.llm_api_key or settings.llm_base_url)
    if settings.static_only:
        llm = "off (IDO_STATIC_ONLY: Semgrep/CodeQL only)"
    else:
        llm = "configured" if configured else "not configured (IDO_LLM_API_KEY unset)"
    info = {"llm": llm, "pipeline": settings.pipeline}
    if settings.proof_enabled:
        from ido.proof.stage import runtime_report

        # the proof worker's last report from Redis: never runs docker here
        _, runtime_check = runtime_report(settings)
        if runtime_check:
            info["proof_runtime_check"] = runtime_check
    return info
