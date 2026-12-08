"""TR-010 metrics: Prometheus text exposition, no extra dependency.

Two sources:
- in-process HTTP counters, fed by the request middleware (API latency,
  error rate per route template; per API process, reset on restart);
- the database, read at scrape time (jobs by status, findings, gate
  rejections, LLM calls / tokens / latency / cost, cap state, degraded
  reviews). Those are global across workers because every worker writes
  them to Postgres.

Covered from the TRD "Observability > Metrics" list: API latency, error rate,
queue/job failures, agent LLM latency, token usage, AI cost per review,
finding confidence distribution. Static-analysis run time and the human
dismissal rate belong to the static-analysis and resolution features and
are exported once those tables exist.
"""

from __future__ import annotations

import threading
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.core.config import Settings, get_settings
from ido.db.models import AuditEvent, Finding, LlmSpend, ReviewJob
from ido.github import render_guard

_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0)
_CONFIDENCE_BUCKETS = (0.2, 0.4, 0.55, 0.7, 0.8, 0.9, 1.0)


class HttpMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.count: dict[tuple[str, str, str], int] = defaultdict(int)
        self.duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self.duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self.buckets: dict[tuple[str, str], list[int]] = defaultdict(
            lambda: [0] * len(_LATENCY_BUCKETS)
        )

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        with self._lock:
            self.count[(method, route, str(status))] += 1
            key = (method, route)
            self.duration_sum[key] += seconds
            self.duration_count[key] += 1
            counts = self.buckets[key]
            for i, upper in enumerate(_LATENCY_BUCKETS):
                if seconds <= upper:
                    counts[i] += 1

    def render(self) -> list[str]:
        out = [
            "# HELP ido_http_requests_total HTTP requests by route template and status.",
            "# TYPE ido_http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status), n in sorted(self.count.items()):
                out.append(
                    f'ido_http_requests_total{{method="{method}",route="{route}",'
                    f'status="{status}"}} {n}'
                )
            out += [
                "# HELP ido_http_request_duration_seconds API latency (excludes the async "
                "review pipeline).",
                "# TYPE ido_http_request_duration_seconds histogram",
            ]
            for (method, route), counts in sorted(self.buckets.items()):
                labels = f'method="{method}",route="{route}"'
                for upper, n in zip(_LATENCY_BUCKETS, counts, strict=True):
                    out.append(
                        f'ido_http_request_duration_seconds_bucket{{{labels},le="{upper}"}} {n}'
                    )
                total = self.duration_count[(method, route)]
                out.append(
                    f'ido_http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {total}'
                )
                out.append(
                    f"ido_http_request_duration_seconds_sum{{{labels}}} "
                    f"{self.duration_sum[(method, route)]:.6f}"
                )
                out.append(f"ido_http_request_duration_seconds_count{{{labels}}} {total}")
        return out


HTTP = HttpMetrics()


def _esc(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render_metrics(session: Session) -> str:
    from ido.llm.budget import day_start, month_start, spend_since

    s = get_settings()
    lines = HTTP.render()
    lines += render_guard.metric_lines()

    lines += [
        "# HELP ido_review_jobs Review jobs by status.",
        "# TYPE ido_review_jobs gauge",
    ]
    for status, n in session.execute(
        select(ReviewJob.status, func.count(ReviewJob.id)).group_by(ReviewJob.status)
    ):
        lines.append(f'ido_review_jobs{{status="{_esc(status)}"}} {n}')

    lines += [
        "# HELP ido_findings Findings by gate status.",
        "# TYPE ido_findings gauge",
    ]
    for status, n in session.execute(
        select(Finding.gate_status, func.count(Finding.id)).group_by(Finding.gate_status)
    ):
        lines.append(f'ido_findings{{gate_status="{_esc(status)}"}} {n}')

    lines += [
        "# HELP ido_finding_confidence Finding confidence distribution.",
        "# TYPE ido_finding_confidence histogram",
    ]
    confidences = [float(c or 0) for c in session.scalars(select(Finding.confidence))]
    for upper in _CONFIDENCE_BUCKETS:
        lines.append(
            f'ido_finding_confidence_bucket{{le="{upper}"}} '
            f"{sum(1 for c in confidences if c <= upper)}"
        )
    lines.append(f'ido_finding_confidence_bucket{{le="+Inf"}} {len(confidences)}')
    lines.append(f"ido_finding_confidence_sum {sum(confidences):.4f}")
    lines.append(f"ido_finding_confidence_count {len(confidences)}")

    lines += [
        "# HELP ido_llm_calls_total LLM calls by role and model.",
        "# TYPE ido_llm_calls_total counter",
        "# HELP ido_llm_tokens_total LLM tokens (prompt + completion) by role and model.",
        "# TYPE ido_llm_tokens_total counter",
        "# HELP ido_llm_cost_usd_total LLM cost in USD by role and model.",
        "# TYPE ido_llm_cost_usd_total counter",
        "# HELP ido_llm_latency_ms_sum Summed agent LLM latency in ms by role and model.",
        "# TYPE ido_llm_latency_ms_sum counter",
    ]
    rows = session.execute(
        select(
            LlmSpend.role,
            LlmSpend.model,
            func.count(LlmSpend.id),
            func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0),
            func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
            func.coalesce(func.sum(LlmSpend.latency_ms), 0.0),
        ).group_by(LlmSpend.role, LlmSpend.model)
    ).all()
    for role, model, calls, tokens, cost, latency in rows:
        labels = f'role="{_esc(role)}",model="{_esc(model)}"'
        lines.append(f"ido_llm_calls_total{{{labels}}} {calls}")
        lines.append(f"ido_llm_tokens_total{{{labels}}} {tokens}")
        lines.append(f"ido_llm_cost_usd_total{{{labels}}} {float(cost):.6f}")
        lines.append(f"ido_llm_latency_ms_sum{{{labels}}} {float(latency):.1f}")

    reviews_costed = session.execute(
        select(
            func.count(func.distinct(LlmSpend.review_job_id)), func.sum(LlmSpend.cost_usd)
        ).where(LlmSpend.review_job_id.is_not(None))
    ).one()
    n_reviews, review_cost = int(reviews_costed[0] or 0), float(reviews_costed[1] or 0.0)
    lines += [
        "# HELP ido_llm_cost_per_review_usd Average AI cost per review job.",
        "# TYPE ido_llm_cost_per_review_usd gauge",
        f"ido_llm_cost_per_review_usd {review_cost / n_reviews if n_reviews else 0.0:.6f}",
        "# HELP ido_llm_spend_usd Spend in the current UTC window.",
        "# TYPE ido_llm_spend_usd gauge",
        f'ido_llm_spend_usd{{window="day"}} {spend_since(session, day_start()):.6f}',
        f'ido_llm_spend_usd{{window="month"}} {spend_since(session, month_start()):.6f}',
        "# HELP ido_llm_cap_usd Configured spend caps.",
        "# TYPE ido_llm_cap_usd gauge",
        f'ido_llm_cap_usd{{window="review"}} {s.max_usd_per_run}',
        f'ido_llm_cap_usd{{window="day"}} {s.max_usd_per_day}',
        f'ido_llm_cap_usd{{window="month"}} {s.max_usd_per_month}',
        f'ido_llm_cap_usd{{window="installation_day"}} {s.max_usd_per_installation_day}',
    ]
    degraded = session.scalar(
        select(func.count(AuditEvent.id)).where(AuditEvent.action == "budget_exceeded")
    )
    lines += [
        "# HELP ido_reviews_budget_degraded_total LLM stages stopped by a cost cap.",
        "# TYPE ido_reviews_budget_degraded_total counter",
        f"ido_reviews_budget_degraded_total {degraded or 0}",
    ]
    lines += _queue_lines()
    return "\n".join(lines) + "\n"


def _queue_lines() -> list[str]:
    """Queue backlog (TRD alert: queue backlog growth). Best-effort: Redis may be down."""
    s = get_settings()
    out = [
        "# HELP ido_queue_depth Jobs waiting per RQ queue (-1 = Redis unreachable).",
        "# TYPE ido_queue_depth gauge",
    ]
    queues = [q.strip() for q in s.worker_queues.split(",") if q.strip()]
    if s.proof_enabled:
        from ido.proof.jobs import proof_queue_name

        if proof_queue_name(s) not in queues:
            queues.append(proof_queue_name(s))  # served by the separate proof worker
    try:
        import redis as redis_lib
        from rq import Queue

        conn = redis_lib.Redis.from_url(s.redis_url, socket_connect_timeout=1, socket_timeout=1)
        for name in queues:
            out.append(
                f'ido_queue_depth{{queue="{_esc(name)}"}} {Queue(name, connection=conn).count}'
            )
    except Exception:  # noqa: BLE001 - metrics must never fail the scrape
        out += [f'ido_queue_depth{{queue="{_esc(name)}"}} -1' for name in queues]
    if s.proof_enabled:
        out += _proof_worker_lines(s)
    return out


def _proof_worker_lines(s: Settings) -> list[str]:
    """Workers on the proof queue (alert on 0: queued proofs would only be
    swept as "did not finish")."""
    from ido.proof.jobs import proof_queue_name, proof_workers

    name = proof_queue_name(s)
    try:
        import redis as redis_lib

        conn = redis_lib.Redis.from_url(s.redis_url, socket_connect_timeout=1, socket_timeout=1)
        n = proof_workers(s, conn)
    except Exception:  # noqa: BLE001 - metrics must never fail the scrape
        n = -1
    return [
        "# HELP ido_proof_queue_workers Workers listening on the proof queue "
        "(-1 = Redis unreachable).",
        "# TYPE ido_proof_queue_workers gauge",
        f'ido_proof_queue_workers{{queue="{_esc(name)}"}} {n}',
    ]
