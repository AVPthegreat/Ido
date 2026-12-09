"""Liveness and readiness endpoints.

/healthz answers "is the process alive" (no I/O).
/readyz answers "are dependencies reachable" (Postgres, Redis) and returns
503 when any check fails, so orchestrators can act on it.

Both are public (no token), so /readyz says only the status and, for a
failed check, the exception type. The setup (LLM, pipeline, proof sandbox and
runtime, warnings, env var names) is `ido check-config`'s; the full error
messages are in the API log.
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
        },
    )
