import logging

import stripe

log = logging.getLogger(__name__)


def charge(order):
    for attempt in range(3):
        try:
            return stripe.PaymentIntent.create(amount=order.cents, currency="usd")
        except stripe.error.APIConnectionError:
            log.warning("retrying charge without an idempotency_key")  # TODO idempotency_key
            continue
    raise RuntimeError("stripe unavailable")
