"""Enforced LLM cost caps (BRD constraint "LLM API rate limits / cost", BR-009).

Four caps, all env-configurable (see core.config):

    IDO_MAX_USD_PER_RUN              one review job          (default $0.50)
    IDO_MAX_TOKENS_PER_RUN           one review job, tokens  (default 250k)
    IDO_MAX_USD_PER_DAY              everything, UTC day     (default $2.00)
    IDO_MAX_USD_PER_MONTH            everything, UTC month   (default $15.00)
    IDO_MAX_USD_PER_INSTALLATION_DAY one installation, day   (default $1.00)

How it is enforced:
- `BudgetGuard` is created per review job with the spend already recorded
  today / this month (from `llm_spend`), so caps hold across workers.
- Every agent's client is wrapped in `BudgetedClient`. Before a call it
  projects the worst case (estimated prompt tokens + the full output budget)
  and refuses with `BudgetExceeded` if any cap would be crossed. So a cap is
  never overshot by more than one repair re-ask, and never by a whole review.
- After a call the real usage + USD cost is recorded and queued for
  `llm_spend`; pipelines `flush()` at each stage boundary.
- Pipelines catch `BudgetExceeded` and degrade: no further LLM stages, the
  review is "static analysis only" and the PR summary says why.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.core.config import get_settings
from ido.db.models import LlmSpend, utcnow_naive
from ido.llm.client import LLMClient, T
from ido.llm.pricing import cost_usd, estimate_tokens
from ido.llm.schema import LLMUsage


class BudgetExceeded(Exception):
    def __init__(self, cap: str, detail: str) -> None:
        super().__init__(f"{cap}: {detail}")
        self.cap = cap
        self.detail = detail


@dataclass(frozen=True)
class BudgetLimits:
    usd_per_run: float
    tokens_per_run: int
    usd_per_day: float
    usd_per_month: float
    usd_per_installation_day: float
    max_output_tokens: int

    @classmethod
    def from_settings(cls) -> BudgetLimits:
        s = get_settings()
        return cls(
            usd_per_run=s.max_usd_per_run,
            tokens_per_run=s.max_tokens_per_run,
            usd_per_day=s.max_usd_per_day,
            usd_per_month=s.max_usd_per_month,
            usd_per_installation_day=s.max_usd_per_installation_day,
            max_output_tokens=s.llm_max_output_tokens,
        )


def day_start(now: datetime | None = None) -> datetime:
    now = now or utcnow_naive()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def month_start(now: datetime | None = None) -> datetime:
    return day_start(now).replace(day=1)


def spend_since(session: Session, since: datetime, *, installation_id: int | None = None) -> float:
    q = select(func.coalesce(func.sum(LlmSpend.cost_usd), 0.0)).where(LlmSpend.created_at >= since)
    if installation_id is not None:
        q = q.where(LlmSpend.installation_id == installation_id)
    return float(session.scalar(q) or 0.0)


def job_spend(session: Session, job_id: uuid.UUID, *, since: datetime | None = None) -> float:
    q = select(func.coalesce(func.sum(LlmSpend.cost_usd), 0.0)).where(
        LlmSpend.review_job_id == job_id
    )
    if since is not None:
        q = q.where(LlmSpend.created_at >= since)
    return float(session.scalar(q) or 0.0)


def job_tokens(session: Session, job_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(
                func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0)
            ).where(LlmSpend.review_job_id == job_id)
        )
        or 0
    )


@dataclass
class BudgetGuard:
    limits: BudgetLimits
    prior_day_usd: float = 0.0
    prior_month_usd: float = 0.0
    prior_installation_day_usd: float = 0.0
    review_job_id: uuid.UUID | None = None
    fix_request_id: str | None = None
    installation_id: int | None = None

    run_usd: float = 0.0
    run_tokens: int = 0
    # spend of earlier attempts of the same review job (RQ retries), already in
    # run_usd / run_tokens: a retry continues the job's budget, never a fresh one
    carried_usd: float = 0.0
    calls: int = 0
    # a tighter per-run USD cap for this job only (chunked review,
    # IDO_CHUNKED_MAX_USD_PER_PR); None = limits.usd_per_run
    run_cap_usd: float | None = None
    # worst-case cost of calls that have started but not been recorded yet,
    # so parallel calls cannot together cross a cap
    _reserved_usd: float = 0.0
    _reserved_tokens: int = 0
    by_role: dict[str, dict] = field(default_factory=dict)
    exceeded: BudgetExceeded | None = None
    _pending: list[LlmSpend] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def for_job(
        cls,
        session: Session,
        *,
        review_job_id: uuid.UUID | None = None,
        fix_request_id: str | None = None,
        installation_id: int | None = None,
        limits: BudgetLimits | None = None,
    ) -> BudgetGuard:
        now = utcnow_naive()
        # a retried job (RQ retry after a crash or timeout) keeps what its
        # earlier attempts spent: counted in run_usd, and taken out of the
        # day/month totals so it is not counted twice
        carried = carried_day = carried_month = 0.0
        carried_tokens = 0
        if review_job_id is not None:
            carried = job_spend(session, review_job_id)
            if carried:
                carried_day = job_spend(session, review_job_id, since=day_start(now))
                carried_month = job_spend(session, review_job_id, since=month_start(now))
                carried_tokens = job_tokens(session, review_job_id)
        return cls(
            limits=limits or BudgetLimits.from_settings(),
            prior_day_usd=spend_since(session, day_start(now)) - carried_day,
            prior_month_usd=spend_since(session, month_start(now)) - carried_month,
            prior_installation_day_usd=(
                spend_since(session, day_start(now), installation_id=installation_id) - carried_day
                if installation_id is not None
                else 0.0
            ),
            run_usd=carried,
            run_tokens=carried_tokens,
            carried_usd=carried,
            review_job_id=review_job_id,
            fix_request_id=fix_request_id,
            installation_id=installation_id,
        )

    # -- checks ---------------------------------------------------------------------

    def _violation(
        self, extra_usd: float, extra_tokens: int, *, spent_counts: bool = False
    ) -> BudgetExceeded | None:
        """A cap that the projection would cross (or, for preflight, has reached)."""
        lim = self.limits
        run_usd = self.run_usd + self._reserved_usd + extra_usd
        checks = [
            ("per_review_usd", run_usd, self._run_cap()),
            ("per_day_usd", self.prior_day_usd + run_usd, lim.usd_per_day),
            ("per_month_usd", self.prior_month_usd + run_usd, lim.usd_per_month),
        ]
        if self.installation_id is not None:
            checks.append(
                (
                    "per_installation_day_usd",
                    self.prior_installation_day_usd + run_usd,
                    lim.usd_per_installation_day,
                )
            )
        for cap, projected, limit in checks:
            if projected > limit or (spent_counts and projected >= limit):
                return BudgetExceeded(cap, f"projected ${projected:.4f} > cap ${limit:.2f}")
        tokens = self.run_tokens + self._reserved_tokens + extra_tokens
        if tokens > lim.tokens_per_run:
            return BudgetExceeded(
                "per_review_tokens", f"projected {tokens} tokens > cap {lim.tokens_per_run}"
            )
        return None

    def _run_cap(self) -> float:
        if self.run_cap_usd is None:
            return self.limits.usd_per_run
        return min(self.limits.usd_per_run, self.run_cap_usd)

    def tighten_run_cap(self, usd: float) -> None:
        """A hard per-run cap below IDO_MAX_USD_PER_RUN for this job (never above it)."""
        with self._lock:
            self.run_cap_usd = usd if self.run_cap_usd is None else min(self.run_cap_usd, usd)

    def headroom(self) -> tuple[float, int]:
        """(USD, tokens) this job may still spend before the tightest cap
        (per run, day, month, installation-day), after the calls in flight.
        Never negative."""
        with self._lock:
            lim = self.limits
            spent = self.run_usd + self._reserved_usd
            usd = [
                self._run_cap() - spent,
                lim.usd_per_day - self.prior_day_usd - spent,
                lim.usd_per_month - self.prior_month_usd - spent,
            ]
            if self.installation_id is not None:
                usd.append(lim.usd_per_installation_day - self.prior_installation_day_usd - spent)
            tokens = lim.tokens_per_run - self.run_tokens - self._reserved_tokens
            return max(0.0, min(usd)), max(0, tokens)

    def preflight(self) -> None:
        """Before any LLM call: refuse at once if a shared cap is already spent."""
        with self._lock:
            problem = self._violation(0.0, 0, spent_counts=True)
            if problem is None and self._run_cap() <= 0:
                problem = BudgetExceeded("per_review_usd", "cap is $0")
            if problem is not None:
                self.exceeded = self.exceeded or problem
                raise problem

    def check(self, role: str, model: str, prompt_text: str) -> None:
        est_in = estimate_tokens(prompt_text)
        est_out = self.limits.max_output_tokens
        est_cost = cost_usd(model, est_in, est_out)
        with self._lock:
            problem = self._violation(est_cost, est_in + est_out)
            if problem is not None:
                self.exceeded = self.exceeded or problem
                raise problem

    def reserve(self, role: str, model: str, prompt_text: str) -> tuple[float, int]:
        """`check` + hold the call's worst case (full output cap) until
        `release`: calls running in parallel count against the caps."""
        est_in = estimate_tokens(prompt_text)
        est_out = self.limits.max_output_tokens
        est_cost = cost_usd(model, est_in, est_out)
        with self._lock:
            problem = self._violation(est_cost, est_in + est_out)
            if problem is not None:
                self.exceeded = self.exceeded or problem
                raise problem
            self._reserved_usd += est_cost
            self._reserved_tokens += est_in + est_out
        return est_cost, est_in + est_out

    def release(self, reservation: tuple[float, int]) -> None:
        with self._lock:
            self._reserved_usd = max(0.0, self._reserved_usd - reservation[0])
            self._reserved_tokens = max(0, self._reserved_tokens - reservation[1])

    def record(self, role: str, usage: LLMUsage) -> None:
        with self._lock:
            self.run_usd += usage.cost_usd
            self.run_tokens += usage.total_tokens
            self.calls += max(1, usage.calls)
            slot = self.by_role.setdefault(
                role, {"model": usage.model, "calls": 0, "tokens": 0, "cost_usd": 0.0}
            )
            slot["calls"] += max(1, usage.calls)
            slot["tokens"] += usage.total_tokens
            slot["cost_usd"] = round(slot["cost_usd"] + usage.cost_usd, 6)
            self._pending.append(
                LlmSpend(
                    created_at=utcnow_naive(),
                    review_job_id=self.review_job_id,
                    fix_request_id=self.fix_request_id,
                    installation_id=self.installation_id,
                    role=role,
                    model=usage.model or "unknown",
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cost_usd=usage.cost_usd,
                    latency_ms=usage.latency_ms,
                    cached=usage.cached,
                    degraded=usage.degraded,
                )
            )

    def flush(self, session: Session) -> None:
        """Persist recorded calls (call from the pipeline's own thread)."""
        with self._lock:
            pending, self._pending = self._pending, []
        if pending:
            session.add_all(pending)
            session.flush()

    def summary(self) -> dict:
        return {
            "cost_usd": round(self.run_usd, 6),
            "carried_usd": round(self.carried_usd, 6),
            "tokens": self.run_tokens,
            "calls": self.calls,
            "by_role": self.by_role,
            "caps": {
                "per_review_usd": self._run_cap(),
                "per_review_tokens": self.limits.tokens_per_run,
                "per_day_usd": self.limits.usd_per_day,
                "per_month_usd": self.limits.usd_per_month,
                "per_installation_day_usd": self.limits.usd_per_installation_day,
            },
            "exceeded": (
                {"cap": self.exceeded.cap, "detail": self.exceeded.detail}
                if self.exceeded
                else None
            ),
        }


class BudgetedClient:
    """LLMClient decorator: check the caps, call, record the spend."""

    def __init__(self, inner: LLMClient, guard: BudgetGuard, role: str) -> None:
        self.inner = inner
        self.guard = guard
        self.role = role
        self.model = str(getattr(inner, "model", "unknown"))

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        reservation = self.guard.reserve(self.role, self.model, system + user)
        try:
            parsed, usage = self.inner.structured(
                system=system, user=user, schema=schema, temperature=temperature
            )
        finally:
            self.guard.release(reservation)
        self.guard.record(self.role, usage)
        return parsed, usage


def budget_router(router, guard: BudgetGuard):  # noqa: ANN001,ANN201 - avoids an import cycle
    """Wrap every role's client of a ModelRouter in BudgetedClient."""
    return router.map_clients(lambda role, client: BudgetedClient(client, guard, role))


def spend_report(session: Session, *, recent: int = 20) -> dict:
    """Spend summary for /api/admin/spend and /metrics."""
    s = get_settings()
    now = utcnow_naive()
    today = spend_since(session, day_start(now))
    month = spend_since(session, month_start(now))
    rows = session.execute(
        select(
            LlmSpend.model,
            LlmSpend.role,
            func.count(LlmSpend.id),
            func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0),
            func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
        )
        .where(LlmSpend.created_at >= month_start(now))
        .group_by(LlmSpend.model, LlmSpend.role)
    ).all()
    per_review = session.execute(
        select(
            LlmSpend.review_job_id,
            func.count(LlmSpend.id),
            func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
            func.max(LlmSpend.created_at),
        )
        .where(LlmSpend.review_job_id.is_not(None))
        .group_by(LlmSpend.review_job_id)
        .order_by(func.max(LlmSpend.created_at).desc())
        .limit(recent)
    ).all()
    return {
        "currency": "USD",
        "today": {
            "spent": round(today, 6),
            "cap": s.max_usd_per_day,
            "remaining": round(max(0.0, s.max_usd_per_day - today), 6),
        },
        "month": {
            "spent": round(month, 6),
            "cap": s.max_usd_per_month,
            "remaining": round(max(0.0, s.max_usd_per_month - month), 6),
        },
        "per_review_cap": s.max_usd_per_run,
        "per_review_token_cap": s.max_tokens_per_run,
        "per_installation_day_cap": s.max_usd_per_installation_day,
        "month_by_model_role": [
            {
                "model": m,
                "role": r,
                "calls": int(c),
                "tokens": int(t),
                "cost_usd": round(float(u), 6),
            }
            for m, r, c, t, u in rows
        ],
        "recent_reviews": [
            {
                "job_id": str(j),
                "calls": int(c),
                "cost_usd": round(float(u), 6),
                "last_call_at": last.isoformat() if last else None,
            }
            for j, c, u, last in per_review
        ],
        "window": {
            "day_start_utc": day_start(now).isoformat(),
            "month_start_utc": month_start(now).isoformat(),
            "next_reset_utc": (day_start(now) + timedelta(days=1)).replace(tzinfo=UTC).isoformat(),
        },
    }
