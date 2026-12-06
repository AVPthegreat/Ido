import stripe


def refund_options(order):
    return {"idempotency_key": f"refund-{order.id}"}


def charge(order):
    for attempt in range(3):
        try:
            return stripe.PaymentIntent.create(amount=order.cents, currency="usd")
        except stripe.error.APIConnectionError:
            continue
    raise RuntimeError("stripe unavailable")
