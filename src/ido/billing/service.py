"""Subscriptions: checkout, seat changes, cancel, and idempotent webhook handling.

Local money state changes ONLY in `apply_event`, i.e. when the provider says so in a
signed webhook. Asking for a checkout, a seat change or a cancel only asks the
provider; the dashboard shows "requested" until the webhook arrives.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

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
from ido.db.models_billing import BillingEvent, Subscription, SubscriptionStatus, Tenant

logger = logging.getLogger("ido.billing")

PROVIDER_FOR_CURRENCY = {"INR": "razorpay", "USD": "stripe"}
_LIVE_STATUSES = (SubscriptionStatus.active.value, SubscriptionStatus.past_due.value)
CHECKOUT_REUSE = timedelta(hours=1)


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
    if live_subscription(session, tenant.id) is not None:
        raise BillingError(
            "This team already has a subscription. Change its seats or cancel it instead.",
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
        result = provider.create_checkout(tenant_id=tenant.id, seats=seats)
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
    session: Session, provider: str, event: ProviderEvent
) -> Subscription | None:
    """The subscription row an event is about, LOCKED (Postgres row lock) so two events
    of the same subscription are applied one after the other, never interleaved."""
    if event.subscription_id:
        sub = session.scalar(
            select(Subscription)
            .where(
                Subscription.provider == provider,
                Subscription.provider_subscription_id == event.subscription_id,
            )
            .with_for_update()
        )
        if sub is not None:
            return sub
    if event.checkout_id:
        sub = session.scalar(
            select(Subscription)
            .where(
                Subscription.provider == provider,
                Subscription.provider_checkout_id == event.checkout_id,
            )
            .with_for_update()
        )
        if sub is not None:
            return sub
    if event.tenant_hint is not None and event.subscription_id:
        # Stripe may send the subscription's own events before checkout.session.completed.
        # The hint is metadata Ido itself set at checkout, inside a signed event. It links
        # only when exactly ONE open checkout of that team has no subscription yet;
        # otherwise the event is answered 409 and Stripe retries it after
        # checkout.session.completed has linked the right row by its checkout id.
        rows = list(
            session.scalars(
                select(Subscription)
                .where(
                    Subscription.provider == provider,
                    Subscription.tenant_id == event.tenant_hint,
                    Subscription.status == SubscriptionStatus.pending.value,
                    Subscription.provider_subscription_id.is_(None),
                )
                .limit(2)
                .with_for_update()
            )
        )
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
    sub = _find_subscription(session, provider, event)
    if sub is None and (event.subscription_id or event.checkout_id):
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
        record.result = "ignored"
        session.flush()
        return "ignored"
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


def _cancel_duplicate(
    session: Session, sub: Subscription, providers: dict[str, BillingProvider] | None
) -> None:
    """Two checkouts of one team both paid: keep the older subscription, cancel the
    newer one at the provider at once (no renewal), and flag it for a refund."""
    other = session.scalar(
        select(Subscription).where(
            Subscription.tenant_id == sub.tenant_id,
            Subscription.id != sub.id,
            Subscription.status.in_(_LIVE_STATUSES),
        )
    )
    if other is None:
        return
    newer = sub if (sub.created_at, sub.id) > (other.created_at, other.id) else other
    ok = False
    try:
        providers = providers if providers is not None else build_providers()
    except Exception:  # noqa: BLE001 - flagging must still happen
        providers = {}
    provider = providers.get(newer.provider)
    if provider is not None and newer.provider_subscription_id:
        try:
            provider.cancel(newer.provider_subscription_id, immediately=True)
            ok = True
        except ProviderError as exc:
            logger.warning("duplicate cancel failed for tenant %s: %s", sub.tenant_id, exc)
    audit(
        session,
        actor=f"billing:{newer.provider}",
        action="billing_duplicate_subscription",
        entity_type="tenant",
        entity_id=sub.tenant_id,
        payload={
            "kept_row": other.id if newer is sub else sub.id,
            "cancelled_row": newer.id,
            "cancelled_at_provider": ok,
            "refund_needed": True,
        },
    )


def duplicate_subscriptions(session: Session, tenant_id: int) -> bool:
    rows = session.scalars(
        select(Subscription.id).where(
            Subscription.tenant_id == tenant_id, Subscription.status.in_(_LIVE_STATUSES)
        )
    ).all()
    return len(rows) > 1
