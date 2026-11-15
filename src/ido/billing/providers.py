"""Payment providers behind one interface: Razorpay (INR: UPI, cards) and Stripe (USD).

TEST MODE ONLY by default. A provider is switched on only when every one of its
settings is present AND its key is a test key (rzp_test_*, sk_test_*/rk_test_*).
A live key is refused (the provider stays off, logged once) unless IDO_BILLING_LIVE=1,
which is the founder's decision (docs/billing.md). Keys are read from settings by
name and never logged, stored or returned.

The provider is the source of truth for money: Ido's subscription rows change only
when a signed webhook says so (ido.billing.service.apply_event). Webhook checks:
  - Razorpay: X-Razorpay-Signature = hex HMAC-SHA256(webhook secret, raw body);
    the body's `created_at` must be within REPLAY_WINDOW (Razorpay retries for 24 h);
    X-Razorpay-Event-Id is required.
  - Stripe: Stripe-Signature `t=<unix>,v1=<hex>`; v1 = HMAC-SHA256(secret, "t.body");
    `t` must be within 5 minutes of now (Stripe's own tolerance).
Both compare in constant time. Replays are also caught by the unique (provider,
event id) and (provider, body SHA-256) in `billing_events`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx

from ido.core.config import Settings, get_settings
from ido.db.models_billing import SubscriptionStatus

logger = logging.getLogger("ido.billing")

RAZORPAY_API = "https://api.razorpay.com/v1"
STRIPE_API = "https://api.stripe.com/v1"
STRIPE_TOLERANCE = timedelta(minutes=5)
RAZORPAY_REPLAY_WINDOW = timedelta(days=3)
MAX_WEBHOOK_BYTES = 256 * 1024


class ProviderError(Exception):
    """The provider refused or could not be reached. Never carries keys."""


class WebhookRejected(Exception):
    """Signature, freshness or shape check failed (answered 400/401, nothing written)."""

    def __init__(self, reason: str, *, status: int = 401) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class CheckoutResult:
    url: str
    subscription_id: str | None = None  # Razorpay: known at once
    checkout_id: str | None = None  # Stripe: the checkout session id


@dataclass(frozen=True)
class ProviderEvent:
    event_id: str
    event_type: str
    created_at: datetime | None
    subscription_id: str | None = None
    checkout_id: str | None = None
    tenant_hint: int | None = None  # our own id, put in metadata/notes at checkout
    status: str | None = None  # a SubscriptionStatus value; None = no status change
    seats: int | None = None
    period_end: datetime | None = None
    cancel_at_period_end: bool | None = None
    customer_id: str | None = None
    item_id: str | None = None
    # an event that can legitimately arrive before the row it belongs to is linked
    # (Stripe invoices carry no Ido metadata): retried for a while when unmatched
    may_precede_link: bool = False


class BillingProvider(Protocol):
    name: str
    currency: str
    live: bool

    supports_resume: bool

    def create_checkout(
        self, *, tenant_id: int, seats: int, start_at: datetime | None = None
    ) -> CheckoutResult: ...

    def resume(self, subscription_id: str) -> None: ...

    def update_seats(self, subscription_id: str, item_id: str | None, seats: int) -> None: ...

    def cancel(self, subscription_id: str, *, immediately: bool = False) -> None: ...

    def verify_and_parse(
        self, raw: bytes, headers: Mapping[str, str], now: datetime
    ) -> ProviderEvent: ...


def _ts(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return datetime.fromtimestamp(value, UTC).replace(tzinfo=None)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _tenant_hint(meta: Any) -> int | None:
    if not isinstance(meta, dict):
        return None
    raw = meta.get("ido_tenant_id")
    if isinstance(raw, str) and raw.isdigit() and len(raw) < 12:
        return int(raw)
    return None


def _load(raw: bytes) -> dict:
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise WebhookRejected("invalid json", status=400) from None
    if not isinstance(body, dict):
        raise WebhookRejected("invalid json", status=400)
    return body


def _http_error(provider: str, exc: Exception) -> ProviderError:
    return ProviderError(f"{provider} request failed ({type(exc).__name__})")


# --- Razorpay -------------------------------------------------------------------------------

_RAZORPAY_STATUS = {
    "active": SubscriptionStatus.active.value,
    "pending": SubscriptionStatus.past_due.value,  # a charge failed, Razorpay is retrying
    "halted": SubscriptionStatus.past_due.value,  # retries exhausted (grace then Free)
    "paused": SubscriptionStatus.past_due.value,
    "cancelled": SubscriptionStatus.cancelled.value,
    "completed": SubscriptionStatus.cancelled.value,
    "expired": SubscriptionStatus.cancelled.value,
    # "created" / "authenticated": nothing paid yet -> no change
}


class RazorpayProvider:
    name = "razorpay"
    currency = "INR"
    # Razorpay has no "undo cancel at cycle end": a new subscription starting at the
    # end of the paid period is opened instead (ido.billing.service.resume).
    supports_resume = False

    def __init__(self, settings: Settings, *, live: bool, http: httpx.Client | None = None):
        self._key_id = settings.razorpay_key_id
        self._key_secret = settings.razorpay_key_secret
        self._webhook_secret = settings.razorpay_webhook_secret
        self._plan_id = settings.razorpay_plan_id_team
        self.live = live
        self._http = http or httpx.Client(timeout=15.0)

    def _call(self, method: str, path: str, body: dict) -> dict:
        try:
            resp = self._http.request(
                method, f"{RAZORPAY_API}{path}", json=body, auth=(self._key_id, self._key_secret)
            )
        except httpx.HTTPError as exc:
            raise _http_error("Razorpay", exc) from None
        if resp.status_code >= 400:
            raise ProviderError(f"Razorpay answered {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise ProviderError("Razorpay sent an unreadable answer") from None
        return data if isinstance(data, dict) else {}

    def create_checkout(
        self, *, tenant_id: int, seats: int, start_at: datetime | None = None
    ) -> CheckoutResult:
        body: dict[str, Any] = {
            "plan_id": self._plan_id,
            "total_count": 120,  # monthly, up to 10 years; cancel any time
            "quantity": seats,
            "customer_notify": 1,
            "notes": {"ido_tenant_id": str(tenant_id)},
        }
        if start_at is not None and start_at > datetime.now(UTC).replace(tzinfo=None):
            body["start_at"] = int(start_at.replace(tzinfo=UTC).timestamp())
        data = self._call("POST", "/subscriptions", body)
        sub_id, url = data.get("id"), data.get("short_url")
        if (
            not isinstance(sub_id, str)
            or not isinstance(url, str)
            or not url.startswith("https://")
        ):
            raise ProviderError("Razorpay did not return a subscription link")
        return CheckoutResult(url=url, subscription_id=sub_id)

    def resume(self, subscription_id: str) -> None:
        raise ProviderError("Razorpay cannot undo a scheduled cancellation")

    def update_seats(self, subscription_id: str, item_id: str | None, seats: int) -> None:
        # applied at the next renewal: never a mid-cycle charge
        self._call(
            "PATCH",
            f"/subscriptions/{subscription_id}",
            {"quantity": seats, "schedule_change_at": "cycle_end"},
        )

    def cancel(self, subscription_id: str, *, immediately: bool = False) -> None:
        self._call(
            "POST",
            f"/subscriptions/{subscription_id}/cancel",
            {"cancel_at_cycle_end": 0 if immediately else 1},
        )

    def verify_and_parse(
        self, raw: bytes, headers: Mapping[str, str], now: datetime
    ) -> ProviderEvent:
        signature = headers.get("x-razorpay-signature", "")
        expected = hmac.new(self._webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(signature.strip().lower(), expected):
            raise WebhookRejected("bad signature")
        event_id = headers.get("x-razorpay-event-id", "").strip()
        if not event_id or len(event_id) > 100:
            raise WebhookRejected("missing event id", status=400)
        body = _load(raw)
        created = _ts(body.get("created_at"))
        if created is None or abs(now - created) > RAZORPAY_REPLAY_WINDOW:
            raise WebhookRejected("stale or undated event", status=400)
        event_type = str(body.get("event") or "")[:80]
        entity = ((body.get("payload") or {}).get("subscription") or {}).get("entity") or {}
        if not isinstance(entity, dict) or not entity:
            return ProviderEvent(event_id=event_id, event_type=event_type, created_at=created)
        sub_id = entity.get("id") if isinstance(entity.get("id"), str) else None
        return ProviderEvent(
            event_id=event_id,
            event_type=event_type,
            created_at=created,
            subscription_id=sub_id,
            tenant_hint=_tenant_hint(entity.get("notes")),
            status=_RAZORPAY_STATUS.get(str(entity.get("status") or "")),
            seats=_int(entity.get("quantity")),
            period_end=_ts(entity.get("current_end")),
            customer_id=entity.get("customer_id")
            if isinstance(entity.get("customer_id"), str)
            else None,
        )


# --- Stripe ---------------------------------------------------------------------------------

_STRIPE_STATUS = {
    "active": SubscriptionStatus.active.value,
    "trialing": SubscriptionStatus.active.value,
    "past_due": SubscriptionStatus.past_due.value,
    "unpaid": SubscriptionStatus.past_due.value,
    "paused": SubscriptionStatus.past_due.value,
    "canceled": SubscriptionStatus.cancelled.value,
    "incomplete_expired": SubscriptionStatus.cancelled.value,
    # "incomplete": first payment not done yet -> no change
}


class StripeProvider:
    name = "stripe"
    currency = "USD"
    supports_resume = True

    def __init__(self, settings: Settings, *, live: bool, http: httpx.Client | None = None):
        self._secret = settings.stripe_secret_key
        self._webhook_secret = settings.stripe_webhook_secret
        self._price_id = settings.stripe_price_id_team
        self._return_url = settings.billing_return_url
        self.live = live
        self._http = http or httpx.Client(timeout=15.0)

    def _call(self, path: str, form: dict[str, str], method: str = "POST") -> dict:
        try:
            resp = self._http.request(
                method,
                f"{STRIPE_API}{path}",
                data=form or None,
                headers={"Authorization": f"Bearer {self._secret}"},
            )
        except httpx.HTTPError as exc:
            raise _http_error("Stripe", exc) from None
        if resp.status_code >= 400:
            raise ProviderError(f"Stripe answered {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise ProviderError("Stripe sent an unreadable answer") from None
        return data if isinstance(data, dict) else {}

    def resume(self, subscription_id: str) -> None:
        self._call(f"/subscriptions/{subscription_id}", {"cancel_at_period_end": "false"})

    def create_checkout(
        self, *, tenant_id: int, seats: int, start_at: datetime | None = None
    ) -> CheckoutResult:
        form: dict[str, str] = {}
        if start_at is not None:
            # switching from an ending Razorpay plan: the first charge waits until the
            # paid period ends (UNVERIFIED against the live API: docs/billing.md)
            form["subscription_data[trial_end]"] = str(
                int(start_at.replace(tzinfo=UTC).timestamp())
            )
        data = self._call(
            "/checkout/sessions",
            form
            | {
                "mode": "subscription",
                "line_items[0][price]": self._price_id,
                "line_items[0][quantity]": str(seats),
                "success_url": self._return_url,
                "cancel_url": self._return_url,
                "client_reference_id": str(tenant_id),
                "metadata[ido_tenant_id]": str(tenant_id),
                "subscription_data[metadata][ido_tenant_id]": str(tenant_id),
            },
        )
        cs_id, url = data.get("id"), data.get("url")
        if not isinstance(cs_id, str) or not isinstance(url, str) or not url.startswith("https://"):
            raise ProviderError("Stripe did not return a checkout link")
        return CheckoutResult(url=url, checkout_id=cs_id)

    def update_seats(self, subscription_id: str, item_id: str | None, seats: int) -> None:
        if not item_id:
            raise ProviderError("Stripe subscription item unknown; wait for its first event")
        # no proration: the new count is billed from the next invoice, never mid-cycle
        self._call(
            f"/subscriptions/{subscription_id}",
            {
                "items[0][id]": item_id,
                "items[0][quantity]": str(seats),
                "proration_behavior": "none",
            },
        )

    def cancel(self, subscription_id: str, *, immediately: bool = False) -> None:
        if immediately:
            self._call(f"/subscriptions/{subscription_id}", {}, method="DELETE")
        else:
            self._call(f"/subscriptions/{subscription_id}", {"cancel_at_period_end": "true"})

    def verify_and_parse(
        self, raw: bytes, headers: Mapping[str, str], now: datetime
    ) -> ProviderEvent:
        header = headers.get("stripe-signature", "")
        stamp: int | None = None
        sigs: list[str] = []
        for part in header.split(","):
            key, _, value = part.strip().partition("=")
            if key == "t" and value.isdigit() and len(value) < 12:
                stamp = int(value)
            elif key == "v1" and value:
                sigs.append(value.strip().lower())
        if stamp is None or not sigs:
            raise WebhookRejected("bad signature")
        signed = f"{stamp}.".encode() + raw
        expected = hmac.new(self._webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(s, expected) for s in sigs[:5]):
            raise WebhookRejected("bad signature")
        sent = _ts(stamp)
        if sent is None or abs(now - sent) > STRIPE_TOLERANCE:
            raise WebhookRejected("timestamp outside tolerance")
        body = _load(raw)
        event_id = body.get("id")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 100:
            raise WebhookRejected("missing event id", status=400)
        event_type = str(body.get("type") or "")[:80]
        created = _ts(body.get("created"))
        obj = (body.get("data") or {}).get("object") or {}
        if not isinstance(obj, dict):
            obj = {}

        if event_type == "checkout.session.completed":
            return ProviderEvent(
                event_id=event_id,
                event_type=event_type,
                created_at=created,
                checkout_id=obj.get("id") if isinstance(obj.get("id"), str) else None,
                subscription_id=obj.get("subscription")
                if isinstance(obj.get("subscription"), str)
                else None,
                customer_id=obj.get("customer") if isinstance(obj.get("customer"), str) else None,
                tenant_hint=_tenant_hint(obj.get("metadata")),
            )
        if event_type.startswith("customer.subscription."):
            items = ((obj.get("items") or {}).get("data") or [{}]) if isinstance(obj, dict) else []
            item = items[0] if items and isinstance(items[0], dict) else {}
            status = _STRIPE_STATUS.get(str(obj.get("status") or ""))
            if event_type == "customer.subscription.deleted":
                status = SubscriptionStatus.cancelled.value
            period_end = _ts(obj.get("current_period_end")) or _ts(item.get("current_period_end"))
            if event_type == "customer.subscription.deleted":
                period_end = _ts(obj.get("ended_at")) or created
            return ProviderEvent(
                event_id=event_id,
                event_type=event_type,
                created_at=created,
                subscription_id=obj.get("id") if isinstance(obj.get("id"), str) else None,
                tenant_hint=_tenant_hint(obj.get("metadata")),
                status=status,
                seats=_int(item.get("quantity")),
                period_end=period_end,
                cancel_at_period_end=bool(obj.get("cancel_at_period_end")),
                customer_id=obj.get("customer") if isinstance(obj.get("customer"), str) else None,
                item_id=item.get("id") if isinstance(item.get("id"), str) else None,
            )
        if event_type in ("invoice.payment_failed", "invoice.paid"):
            sub = obj.get("subscription")
            details = (obj.get("parent") or {}).get("subscription_details") or {}
            if not isinstance(details, dict):
                details = {}
            if not isinstance(sub, str):  # newer API versions nest it
                sub = details.get("subscription")
            hint = _tenant_hint(details.get("metadata")) or _tenant_hint(
                (obj.get("subscription_details") or {}).get("metadata")
                if isinstance(obj.get("subscription_details"), dict)
                else None
            )
            return ProviderEvent(
                event_id=event_id,
                event_type=event_type,
                created_at=created,
                tenant_hint=hint,
                may_precede_link=True,
                subscription_id=sub if isinstance(sub, str) else None,
                status=SubscriptionStatus.past_due.value
                if event_type == "invoice.payment_failed"
                else SubscriptionStatus.active.value,
            )
        return ProviderEvent(event_id=event_id, event_type=event_type, created_at=created)


# --- configuration ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderStatus:
    name: str
    currency: str
    state: str  # ok | not_configured | refused_live | invalid_key
    live: bool = False


def _mode(key: str, test: tuple[str, ...], live: tuple[str, ...]) -> str | None:
    if key.startswith(test):
        return "test"
    if key.startswith(live):
        return "live"
    return None


def provider_statuses(settings: Settings | None = None) -> list[ProviderStatus]:
    s = settings or get_settings()
    out: list[ProviderStatus] = []
    for name, currency, needed, key, test, live in (
        (
            "razorpay",
            "INR",
            (
                s.razorpay_key_id,
                s.razorpay_key_secret,
                s.razorpay_webhook_secret,
                s.razorpay_plan_id_team,
            ),
            s.razorpay_key_id,
            ("rzp_test_",),
            ("rzp_live_",),
        ),
        (
            "stripe",
            "USD",
            (s.stripe_secret_key, s.stripe_webhook_secret, s.stripe_price_id_team),
            s.stripe_secret_key,
            ("sk_test_", "rk_test_"),
            ("sk_live_", "rk_live_"),
        ),
    ):
        if not all(needed) or not s.billing_return_url.startswith(("https://", "http://")):
            out.append(ProviderStatus(name, currency, "not_configured"))
            continue
        mode = _mode(key, test, live)
        if mode is None:
            out.append(ProviderStatus(name, currency, "invalid_key"))
        elif mode == "live" and not s.billing_live:
            out.append(ProviderStatus(name, currency, "refused_live"))
        else:
            out.append(ProviderStatus(name, currency, "ok", live=mode == "live"))
    return out


_warned: set[str] = set()


def build_providers(
    settings: Settings | None = None, *, http: httpx.Client | None = None
) -> dict[str, BillingProvider]:
    """Only the providers whose status is `ok`. Live keys need IDO_BILLING_LIVE=1."""
    s = settings or get_settings()
    providers: dict[str, BillingProvider] = {}
    for st in provider_statuses(s):
        if st.state in ("refused_live", "invalid_key") and st.name not in _warned:
            _warned.add(st.name)
            logger.warning(
                "billing: %s is OFF (%s). Test keys only unless IDO_BILLING_LIVE=1.",
                st.name,
                st.state,
            )
        if st.state != "ok":
            continue
        if st.name == "razorpay":
            providers["razorpay"] = RazorpayProvider(s, live=st.live, http=http)
        else:
            providers["stripe"] = StripeProvider(s, live=st.live, http=http)
    return providers


def get_billing_providers() -> dict[str, BillingProvider]:
    """FastAPI dependency (tests override it with fakes)."""
    return build_providers()
