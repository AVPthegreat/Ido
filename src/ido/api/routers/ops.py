"""TR-010 operational endpoints: /metrics and /api/admin/spend.

/metrics is Prometheus text. It needs the admin bearer token unless
IDO_METRICS_PUBLIC=true (it reveals spend and volumes, so it is private by
default). /api/admin/spend is the cost dashboard in JSON: today's and this
month's spend against the caps, spend by model and agent role, and the cost
of recent reviews.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ido.api.deps import get_session, require_admin
from ido.api.metrics import render_metrics
from ido.core.config import get_settings
from ido.llm.budget import spend_report
from ido.llm.router import ROLES, model_for_role

router = APIRouter()


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(
    session: Session = Depends(get_session),
    authorization: str | None = Header(default=None),
) -> PlainTextResponse:
    if not get_settings().metrics_public:
        require_admin(authorization)
    return PlainTextResponse(
        render_metrics(session), media_type="text/plain; version=0.0.4; charset=utf-8"
    )


@router.get("/api/admin/spend", dependencies=[Depends(require_admin)])
def spend(session: Session = Depends(get_session)) -> dict:
    report = spend_report(session)
    settings = get_settings()
    report["routing"] = {role: model_for_role(role, settings) for role in ROLES}
    report["pipeline"] = settings.pipeline
    return report
