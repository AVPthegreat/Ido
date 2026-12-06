import stripe


def charge(order):
    receipt = f"order-{order.id}"
    for attempt in range(3):
        try:
            return stripe.PaymentIntent.create(
                amount=order.cents, currency="usd", metadata={"receipt": receipt}
            )
        except stripe.error.APIConnectionError:
            continue
    raise RuntimeError("stripe unavailable")
