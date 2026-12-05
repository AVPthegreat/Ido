import time

import stripe

from app.models import Order


def charge_order(order: Order) -> str:
    last_error = None
    for attempt in range(3):
        try:
            intent = stripe.PaymentIntent.create(
                amount=order.total_cents,
                currency="usd",
                customer=order.customer.stripe_id,
                confirm=True,
            )
            return intent.id
        except stripe.error.APIConnectionError as exc:
            last_error = exc
            time.sleep(2**attempt)
    raise RuntimeError(f"charge failed: {last_error}")
