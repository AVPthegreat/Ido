import time

import stripe

from app.models import Order


def charge_order(order: Order) -> str:
    key = f"order-{order.id}-charge"
    for attempt in range(3):
        try:
            intent = stripe.PaymentIntent.create(
                amount=order.total_cents,
                currency="usd",
                customer=order.customer.stripe_id,
                confirm=True,
                idempotency_key=key,
            )
            return intent.id
        except stripe.error.APIConnectionError:
            time.sleep(2**attempt)
    raise RuntimeError("charge failed")
