"""Refunds against a card charge (amounts in cents)."""


def refundable(charged_cents: int, already_refunded_cents: int, requested_cents: int) -> int:
    """How much of `requested_cents` may be refunded now."""
    remaining = charged_cents - already_refunded_cents
    if remaining <= 0:
        return 0
    return min(requested_cents, remaining)
