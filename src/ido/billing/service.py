"""Subscriptions: checkout, seat changes, cancel, and idempotent webhook handling.

Local money state changes ONLY in `apply_event`, i.e. when the provider says so in a
signed webhook. Asking for a checkout, a seat change or a cancel only asks the
provider; the dashboard shows "requested" until the webhook arrives.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.billing.plans import TEAM, _lock_tenant, get_plan
from ido.billing.providers import (
    BillingProvider,
    ProviderError,
    ProviderEvent,
    build_providers,
)
from ido.core.config import get_settings
from ido.db.models import utcnow_naive
from ido.db.models_billing import (
    BillingEvent,
    RefundOwed,
    Subscription,
    SubscriptionStatus,
    Tenant,
)

logger = logging.getLogger("ido.billing")

PROVIDER_FOR_CURRENCY = {"INR": "razorpay", "USD": "stripe"}
_LIVE_STATUSES = (SubscriptionStatus.active.value, SubscriptionStatus.past_due.value)
CHECKOUT_REUSE = timedelta(hours=1)
RETRY_WINDOW = timedelta(hours=1)
# Stripe Checkout requires a trial end at least 48 h ahead (UNVERIFIED: docs/billing.md)
STRIPE_MIN_TRIAL = timedelta(hours=48)  # how long an unmatched event of ours is retried


class BillingError(Exception):
    def __init__(self, message: str, *, status: int = 400, code: str = "VALIDATION_ERROR"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _seats(seats: int) -> int:
    top = max(1, get_settings().billing_max_seats)
    if seats < 1 or seats > top:
        raise BillingError(f"Seats must be between 1 and {top}.")
    return seats


def live_subscription(session: Session, tenant_id: int) -> Subscription | None:
    """The subscription the tenant is paying for (active or past_due), newest first."""
    return session.scalar(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id, Subscription.status.in_(_LIVE_STATUSES))
        .order_by(Subscription.id.desc())
        .limit(1)
    )


def _provider(providers: dict[str, BillingProvider], name: str) -> BillingProvider:
    provider = providers.get(name)
    if provider is None:
        raise BillingError(
            "Billing is not configured for this currency yet.", status=503, code="BILLING_OFF"
        )
    return provider


@dataclass(frozen=True)
class CheckoutOut:
    url: str
    provider: str
    subscription_row: int


def create_checkout(
    session: Session,
    tenant: Tenant,
    providers: dict[str, BillingProvider],
    *,
    currency: str,
    seats: int,
    actor: str,
) -> CheckoutOut:
    if tenant.status != "active":
        raise BillingError("This team's GitHub App was uninstalled.", status=409, code="CONFLICT")
    name = PROVIDER_FOR_CURRENCY.get(currency.upper())
    if name is None:
        raise BillingError("Currency must be INR or USD.")
    seats = _seats(seats)
    current = live_subscription(session, tenant.id)
    if current is not None and not current.cancel_at_period_end:
        raise BillingError(
            "This team already has a subscription. Change its seats or cancel it instead.",
            status=409,
            code="CONFLICT",
        )
    if current is not None and current.provider == name and _supports_resume(providers, name):
        raise BillingError(
            "This team's subscription is set to end. Resume it instead of paying twice.",
            status=409,
            code="RESUME_AVAILABLE",
        )
    # a team whose plan is ending re-subscribes: the new one starts when the paid
    # period ends, so no day is paid twice. Without a known end date Ido refuses
    # rather than start (and charge) a second subscription at once.
    start_at = None
    if current is not None:
        start_at = current.current_period_end
        if start_at is None:
            raise BillingError(
                "The end of the current paid period is not known yet, so a new subscription "
                "could overlap it. Try again after the provider confirms the subscription.",
                status=409,
                code="PERIOD_END_UNKNOWN",
            )
        if name == "stripe" and start_at - utcnow_naive() < STRIPE_MIN_TRIAL:
            raise BillingError(
                "The current plan ends in less than two days. Subscribe again once it has "
                "ended (the team stays on its plan until then).",
                status=409,
                code="CONFLICT",
            )
    provider = _provider(providers, name)
    plan = get_plan(session, TEAM)
    _lock_tenant(session, tenant.id)  # two admins / a double click: one at a time
    recent = session.scalar(
        select(Subscription)
        .where(
            Subscription.tenant_id == tenant.id,
            Subscription.status == SubscriptionStatus.pending.value,
            Subscription.created_at > utcnow_naive() - CHECKOUT_REUSE,
        )
        .order_by(Subscription.id.desc())
        .limit(1)
    )
    if recent is not None:
        if recent.provider == name and recent.seats == seats and recent.checkout_url:
            # the same checkout again: hand back the open one, never a second payable link
            return CheckoutOut(url=recent.checkout_url, provider=name, subscription_row=recent.id)
        raise BillingError(
            f"A checkout for {recent.seats} seat(s) in {recent.currency} was started less than "
            "an hour ago. Finish or close it; a different one can be started after an hour.",
            status=409,
            code="CONFLICT",
        )
    try:
        result = provider.create_checkout(tenant_id=tenant.id, seats=seats, start_at=start_at)
    except ProviderError as exc:
        logger.warning("checkout failed for tenant %s: %s", tenant.id, exc)
        raise BillingError(
            "The payment provider could not be reached. Nothing was charged; try again.",
            status=503,
            code="PROVIDER_UNAVAILABLE",
        ) from None
    sub = Subscription(
        tenant_id=tenant.id,
        provider=name,
        plan_code=plan.code,
        status=SubscriptionStatus.pending.value,
        seats=seats,
        currency=provider.currency,
        provider_subscription_id=result.subscription_id,
        provider_checkout_id=result.checkout_id,
        checkout_url=result.url,
        created_at=utcnow_naive(),
    )
    session.add(sub)
    session.flush()
    audit(
        session,
        actor=actor,
        action="billing_checkout_created",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={
            "provider": name,
            "seats": seats,
            "subscription_row": sub.id,
            "live": provider.live,
        },
    )
    return CheckoutOut(url=result.url, provider=name, subscription_row=sub.id)


def _supports_resume(providers: dict[str, BillingProvider], name: str) -> bool:
    provider = providers.get(name)
    return bool(provider is not None and provider.supports_resume)


@dataclass(frozen=True)
class ResumeOut:
    message: str
    url: str | None = None


def resume(
    session: Session, tenant: Tenant, providers: dict[str, BillingProvider], *, actor: str
) -> ResumeOut:
    """Keep a subscription that is set to end (e.g. after a reinstall). Stripe un-cancels
    it; Razorpay cannot, so a new subscription is opened that starts when the paid
    period ends (no day paid twice)."""
    if tenant.status != "active":
        raise BillingError("This team's GitHub App was uninstalled.", status=409, code="CONFLICT")
    sub = live_subscription(session, tenant.id)
    if sub is None or not sub.cancel_at_period_end or not sub.provider_subscription_id:
        raise BillingError(
            "There is no ending subscription to resume.", status=409, code="CONFLICT"
        )
    provider = _provider(providers, sub.provider)
    if not provider.supports_resume:
        out = create_checkout(
            session,
            tenant,
            providers,
            currency=provider.currency,
            seats=sub.seats,
            actor=actor,
        )
        return ResumeOut(
            message="Confirm the new subscription; it starts when the current period ends.",
            url=out.url,
        )
    try:
        provider.resume(sub.provider_subscription_id)
    except ProviderError as exc:
        logger.warning("resume failed for tenant %s: %s", tenant.id, exc)
        raise BillingError(
            "The payment provider could not resume the plan. Try again.",
            status=503,
            code="PROVIDER_UNAVAILABLE",
        ) from None
    sub.cancel_at_period_end = False
    audit(
        session,
        actor=actor,
        action="billing_resume_requested",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"provider": sub.provider, "subscription_row": sub.id},
    )
    return ResumeOut(message="The plan will renew as before.")


def request_seat_change(
    session: Session,
    tenant: Tenant,
    providers: dict[str, BillingProvider],
    *,
    seats: int,
    actor: str,
) -> Subscription:
    seats = _seats(seats)
    sub = live_subscription(session, tenant.id)
    if sub is None or not sub.provider_subscription_id:
        raise BillingError("This team has no subscription to change.", status=409, code="CONFLICT")
    provider = _provider(providers, sub.provider)
    try:
        provider.update_seats(sub.provider_subscription_id, sub.provider_item_id, seats)
    except ProviderError as exc:
        logger.warning("seat change failed for tenant %s: %s", tenant.id, exc)
        raise BillingError(
            "The payment provider could not make the change. Nothing changed; try again.",
            status=503,
            code="PROVIDER_UNAVAILABLE",
        ) from None
    audit(
        session,
        actor=actor,
        action="billing_seats_requested",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"provider": sub.provider, "from": sub.seats, "to": seats},
    )
    return sub


def request_cancel(
    session: Session, tenant: Tenant, providers: dict[str, BillingProvider], *, actor: str
) -> Subscription:
    sub = live_subscription(session, tenant.id)
    if sub is None or not sub.provider_subscription_id:
        raise BillingError("This team has no subscription to cancel.", status=409, code="CONFLICT")
    provider = _provider(providers, sub.provider)
    try:
        provider.cancel(sub.provider_subscription_id)
    except ProviderError as exc:
        logger.warning("cancel failed for tenant %s: %s", tenant.id, exc)
        raise BillingError(
            "The payment provider could not cancel right now. Try again.",
            status=503,
            code="PROVIDER_UNAVAILABLE",
        ) from None
    sub.cancel_at_period_end = True  # the provider accepted it
    audit(
        session,
        actor=actor,
        action="billing_cancel_requested",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"provider": sub.provider},
    )
    return sub


def cancel_for_removed_tenant(
    session: Session, tenant: Tenant, providers: dict[str, BillingProvider] | None = None
) -> None:
    """The App was uninstalled: stop renewals so nobody pays for a removed team. Best effort."""
    subs = list(
        session.scalars(
            select(Subscription).where(
                Subscription.tenant_id == tenant.id,
                Subscription.status.in_(_LIVE_STATUSES),
                Subscription.provider_subscription_id.is_not(None),
            )
        )
    )
    if not subs:
        return
    try:
        providers = providers if providers is not None else build_providers()
    except Exception:  # noqa: BLE001 - never fail the installation webhook
        providers = {}
    for sub in subs:
        provider = providers.get(sub.provider)
        ok = False
        if provider is not None and sub.provider_subscription_id:
            try:
                provider.cancel(sub.provider_subscription_id)
                ok = True
                sub.cancel_at_period_end = True
            except ProviderError as exc:
                logger.warning("auto-cancel failed for tenant %s: %s", tenant.id, exc)
        audit(
            session,
            actor="ido-api",
            action="billing_auto_cancel" if ok else "billing_auto_cancel_failed",
            entity_type="tenant",
            entity_id=tenant.id,
            payload={"provider": sub.provider, "subscription_row": sub.id},
        )


# --- webhooks ---------------------------------------------------------------------------------


def _find_subscription(
    session: Session, provider: str, event: ProviderEvent, *, lock: bool = True
) -> Subscription | None:
    """The subscription row an event is about. With `lock`, read FOR UPDATE; apply_event
    reads without a lock, locks the team row, then locks the subscription (one order)."""

    def one(stmt: Any) -> Subscription | None:
        return session.scalar(stmt.with_for_update() if lock else stmt)

    if event.subscription_id:
        sub = one(
            select(Subscription).where(
                Subscription.provider == provider,
                Subscription.provider_subscription_id == event.subscription_id,
            )
        )
        if sub is not None:
            return sub
    if event.checkout_id:
        sub = one(
            select(Subscription).where(
                Subscription.provider == provider,
                Subscription.provider_checkout_id == event.checkout_id,
            )
        )
        if sub is not None:
            return sub
    if event.tenant_hint is not None and event.subscription_id:
        # Stripe may send the subscription's own events before checkout.session.completed.
        # The hint is metadata Ido itself set at checkout, inside a signed event. It links
        # only when exactly ONE open checkout of that team has no subscription yet;
        # otherwise the event is answered 409 and Stripe retries it after
        # checkout.session.completed has linked the right row by its checkout id.
        stmt = (
            select(Subscription)
            .where(
                Subscription.provider == provider,
                Subscription.tenant_id == event.tenant_hint,
                Subscription.status == SubscriptionStatus.pending.value,
                Subscription.provider_subscription_id.is_(None),
            )
            .limit(2)
        )
        rows = list(session.scalars(stmt.with_for_update() if lock else stmt))
        if len(rows) == 1:
            return rows[0]
    return None


def apply_event(
    session: Session,
    provider: str,
    event: ProviderEvent,
    payload_sha256: str,
    providers: dict[str, BillingProvider] | None = None,
) -> str:
    """Apply one verified provider event exactly once. Caller commits.

    Outcomes: applied | stale | duplicate | ignored (about no subscription at all, stored)
    | unknown_subscription (about a subscription or checkout Ido cannot match yet: NOT
    stored, answered 409 so the provider retries it).
    """
    now = utcnow_naive()
    seen = session.scalar(
        select(BillingEvent.id).where(
            BillingEvent.provider == provider,
            or_(
                BillingEvent.event_id == event.event_id,
                BillingEvent.payload_sha256 == payload_sha256,
            ),
        )
    )
    if seen is not None:
        return "duplicate"
    # Lock order is always TEAM row, then SUBSCRIPTION rows (checkout and duplicate
    # handling use the same order), so two webhooks can never deadlock on Postgres.
    sub = _find_subscription(session, provider, event, lock=False)
    if sub is not None:
        _lock_tenant(session, sub.tenant_id)
        sub = session.scalar(
            select(Subscription)
            .where(Subscription.id == sub.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    linked = bool(event.subscription_id or event.checkout_id)
    if (
        sub is None
        and linked
        and (event.tenant_hint is not None or event.may_precede_link)
        and event.created_at is not None
        and now - event.created_at < RETRY_WINDOW
    ):
        # ours (Ido's own metadata) and recent: most likely sent before the event that
        # links it. Not stored and answered 409, so the provider retries it.
        return "unknown_subscription"
    record = BillingEvent(
        provider=provider,
        event_id=event.event_id,
        event_type=event.event_type,
        payload_sha256=payload_sha256,
        event_created_at=event.created_at,
        received_at=now,
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        return "duplicate"
    if sub is None:
        # Never retried forever (providers disable a failing endpoint): stored and
        # acknowledged. One that carries OUR tenant id but still matches nothing after
        # the retry window is an operator alert (a lost checkout row, a manual change).
        record.result = "ignored"
        if linked:
            logger.warning(
                "billing: %s event %s (%s) matches no subscription; ignored",
                provider,
                event.event_id,
                event.event_type,
            )
        if linked and event.tenant_hint is not None:
            record.result = "unmatched_alert"
            logger.error(
                "billing ALERT: %s event %s for team %s matched no subscription after %s",
                provider,
                event.event_id,
                event.tenant_hint,
                RETRY_WINDOW,
            )
            audit(
                session,
                actor=f"billing:{provider}",
                action="billing_unmatched_event",
                entity_type="tenant",
                entity_id=event.tenant_hint,
                payload={
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "subscription_id": event.subscription_id,
                    "checkout_id": event.checkout_id,
                },
            )
        session.flush()
        return "ignored"
    # (the team row is locked above: activations of one team are serialised, so two
    # subscriptions activating at the same moment always see each other)
    result = _apply(session, provider, sub, event, now, providers)
    record.result = result
    session.flush()
    if result == "applied":
        tenant = session.get(Tenant, sub.tenant_id)
        if tenant is not None and tenant.status == "removed" and sub.status in _LIVE_STATUSES:
            # a checkout link opened before the uninstall and paid afterwards
            cancel_for_removed_tenant(session, tenant, providers)
    return result


def _apply(
    session: Session,
    provider: str,
    sub: Subscription,
    event: ProviderEvent,
    now: datetime,
    providers: dict[str, BillingProvider] | None,
) -> str:
    if event.subscription_id and not sub.provider_subscription_id:
        sub.provider_subscription_id = event.subscription_id
    if event.customer_id and not sub.provider_customer_id:
        sub.provider_customer_id = event.customer_id
    if event.item_id:
        sub.provider_item_id = event.item_id
    if (
        event.created_at is not None
        and sub.last_event_at is not None
        and event.created_at < sub.last_event_at
    ):
        return "stale"  # an older event never undoes a newer one
    if event.created_at is not None:
        sub.last_event_at = event.created_at

    before = sub.status
    new = event.status
    if new is not None:
        if before == SubscriptionStatus.cancelled.value and new != before:
            new = None  # cancelled is final at both providers
        elif new == SubscriptionStatus.past_due.value:
            if before == SubscriptionStatus.active.value:
                sub.past_due_since = now
            elif before != SubscriptionStatus.past_due.value:
                new = None  # never paid: a failed first payment is no grace on Team
        else:
            sub.past_due_since = None
    if new is not None:
        sub.status = new
    if event.seats is not None and event.seats >= 1:
        sub.seats = event.seats  # what the provider bills is what the team gets
    if event.period_end is not None:
        sub.current_period_end = event.period_end
    if event.cancel_at_period_end is not None:
        sub.cancel_at_period_end = event.cancel_at_period_end
    sub.updated_at = now

    if before != sub.status:
        audit(
            session,
            actor=f"billing:{provider}",
            action="billing_subscription_status",
            entity_type="tenant",
            entity_id=sub.tenant_id,
            payload={
                "subscription_row": sub.id,
                "from": before,
                "to": sub.status,
                "event_type": event.event_type,
                "seats": sub.seats,
            },
        )
        if sub.status in _LIVE_STATUSES and before not in _LIVE_STATUSES:
            _cancel_duplicate(session, sub, providers)
    return "applied"


def _health(sub: Subscription) -> tuple[int, float, int]:
    """Higher is the one to keep: active before past_due, then the older one."""
    rank = 1 if sub.status == SubscriptionStatus.active.value else 0
    return (rank, -sub.created_at.timestamp(), -sub.id)


def _cancel_duplicate(
    session: Session, sub: Subscription, providers: dict[str, BillingProvider] | None
) -> None:
    """Two subscriptions of one team are paying: keep the healthy one (active over
    past_due, then the older), cancel the other at the provider at once (no renewal),
    and record a refund that stays open until an operator marks it handled. A
    subscription already set to end (cancel at period end) is not a duplicate: a team
    that re-subscribed after cancelling simply lets it run out."""
    other = session.scalar(
        select(Subscription)
        .where(
            Subscription.tenant_id == sub.tenant_id,
            Subscription.id != sub.id,
            Subscription.status.in_(_LIVE_STATUSES),
            Subscription.cancel_at_period_end.is_(False),
        )
        .with_for_update()
    )
    if other is None or sub.cancel_at_period_end:
        return
    keep, drop = (sub, other) if _health(sub) > _health(other) else (other, sub)
    ok = False
    try:
        providers = providers if providers is not None else build_providers()
    except Exception:  # noqa: BLE001 - the refund record must still be written
        providers = {}
    provider = providers.get(drop.provider)
    if provider is not None and drop.provider_subscription_id:
        try:
            provider.cancel(drop.provider_subscription_id, immediately=True)
            ok = True
            drop.cancel_at_period_end = True
        except ProviderError as exc:
            logger.warning("duplicate cancel failed for tenant %s: %s", sub.tenant_id, exc)
    refund = RefundOwed(
        tenant_id=sub.tenant_id,
        subscription_id=drop.id,
        provider=drop.provider,
        reason="duplicate subscription"
        + ("" if ok else " (cancel at the provider FAILED: cancel it by hand)"),
    )
    session.add(refund)
    session.flush()
    logger.error(
        "billing ALERT: team %s paid twice; kept subscription row %s, refund owed for row %s",
        sub.tenant_id,
        keep.id,
        drop.id,
    )
    audit(
        session,
        actor=f"billing:{drop.provider}",
        action="billing_duplicate_subscription",
        entity_type="tenant",
        entity_id=sub.tenant_id,
        payload={
            "kept_row": keep.id,
            "cancelled_row": drop.id,
            "cancelled_at_provider": ok,
            "refund_needed": True,
            "refund_id": refund.id,
        },
    )


def open_refunds(session: Session, tenant_id: int | None = None) -> list[RefundOwed]:
    q = select(RefundOwed).where(RefundOwed.handled_at.is_(None)).order_by(RefundOwed.id)
    if tenant_id is not None:
        q = q.where(RefundOwed.tenant_id == tenant_id)
    return list(session.scalars(q))


def mark_refund_handled(session: Session, refund_id: int, *, actor: str, note: str) -> RefundOwed:
    refund = session.get(RefundOwed, refund_id)
    if refund is None:
        raise BillingError("Refund not found.", status=404, code="NOT_FOUND")
    if refund.handled_at is None:
        refund.handled_at = utcnow_naive()
        refund.handled_by = actor
        refund.note = note[:500]
        audit(
            session,
            actor=actor,
            action="billing_refund_handled",
            entity_type="tenant",
            entity_id=refund.tenant_id,
            payload={"refund_id": refund.id, "note": refund.note},
        )
    return refund


def duplicate_subscriptions(session: Session, tenant_id: int) -> bool:
    rows = session.scalars(
        select(Subscription.id).where(
            Subscription.tenant_id == tenant_id,
            Subscription.status.in_(_LIVE_STATUSES),
            Subscription.cancel_at_period_end.is_(False),  # one that is ending is no duplicate
        )
    ).all()
    return len(rows) > 1
