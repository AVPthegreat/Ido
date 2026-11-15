"""Subscriptions: checkout, seat changes, cancel, and idempotent webhook handling.

Local money state changes ONLY in `apply_event`, i.e. when the provider says so in a
signed webhook. Asking for a checkout, a seat change or a cancel only asks the
provider; the dashboard shows "requested" until the webhook arrives.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.billing.plans import TEAM, get_plan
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
    if event.subscription_id:
        sub = session.scalar(
            select(Subscription).where(
                Subscription.provider == provider,
                Subscription.provider_subscription_id == event.subscription_id,
            )
        )
        if sub is not None:
            return sub
    if event.checkout_id:
        sub = session.scalar(
            select(Subscription).where(
                Subscription.provider == provider,
                Subscription.provider_checkout_id == event.checkout_id,
            )
        )
        if sub is not None:
            return sub
    if event.tenant_hint is not None and event.subscription_id:
        # Stripe may send the subscription's own events before checkout.session.completed.
        # The hint is metadata Ido itself set at checkout, inside a signed event, and it
        # only links a checkout THIS tenant started that has no subscription yet.
        return session.scalar(
            select(Subscription)
            .where(
                Subscription.provider == provider,
                Subscription.tenant_id == event.tenant_hint,
                Subscription.status == SubscriptionStatus.pending.value,
                Subscription.provider_subscription_id.is_(None),
            )
            .order_by(Subscription.id.desc())
            .limit(1)
        )
    return None


def apply_event(
    session: Session,
    provider: str,
    event: ProviderEvent,
    payload_sha256: str,
    providers: dict[str, BillingProvider] | None = None,
) -> str:
    """Apply one verified provider event exactly once. Caller commits. Returns the outcome."""
    now = utcnow_naive()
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

    result = _apply(session, provider, event, now)
    record.result = result
    session.flush()
    if result == "applied":
        _stop_if_team_removed(session, provider, event, providers)
    return result


def _stop_if_team_removed(
    session: Session,
    provider: str,
    event: ProviderEvent,
    providers: dict[str, BillingProvider] | None,
) -> None:
    """A checkout link opened before the App was uninstalled and paid afterwards: cancel
    the renewal at once so a removed team is never billed again (audited)."""
    sub = _find_subscription(session, provider, event)
    tenant = session.get(Tenant, sub.tenant_id) if sub is not None else None
    if (
        sub is not None
        and tenant is not None
        and tenant.status == "removed"
        and sub.status in _LIVE_STATUSES
    ):
        cancel_for_removed_tenant(session, tenant, providers)


def _apply(session: Session, provider: str, event: ProviderEvent, now) -> str:  # noqa: ANN001
    sub = _find_subscription(session, provider, event)
    if sub is None:
        return "unknown_subscription"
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
            if before != SubscriptionStatus.past_due.value:
                sub.past_due_since = now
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
        if sub.status in _LIVE_STATUSES:
            other = session.scalar(
                select(Subscription.id).where(
                    Subscription.tenant_id == sub.tenant_id,
                    Subscription.id != sub.id,
                    Subscription.status.in_(_LIVE_STATUSES),
                )
            )
            if other is not None:
                # two checkouts both paid: never silently keep charging twice
                audit(
                    session,
                    actor=f"billing:{provider}",
                    action="billing_duplicate_subscription",
                    entity_type="tenant",
                    entity_id=sub.tenant_id,
                    payload={"subscription_rows": [other, sub.id]},
                )
    return "applied"


def duplicate_subscriptions(session: Session, tenant_id: int) -> bool:
    rows = session.scalars(
        select(Subscription.id).where(
            Subscription.tenant_id == tenant_id, Subscription.status.in_(_LIVE_STATUSES)
        )
    ).all()
    return len(rows) > 1
