import requests
import tenacity


def charge(order):
    headers = {
        "Authorization": f"Bearer {STRIPE_KEY}",
        "Idempotency-Key": f"order-{order.id}",
    }
    data = {"amount": order.cents, "currency": "usd"}
    # The key above is derived from the order id, so every retry below
    # reuses it and Stripe returns the first result instead of charging again.
    # Nothing in between changes the headers.
    log_attempt(order)
    record_metric("charge.start")
    validate(order)

    @tenacity.retry(stop=tenacity.stop_after_attempt(3))
    def go():
        url = STRIPE_API + "/v1/payment_intents"
        return requests.post(url + "?expand[]=latest_charge", data=data, headers=headers)

    return go()
