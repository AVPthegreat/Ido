import razorpay

client = razorpay.Client(auth=(KEY_ID, KEY_SECRET))


def create_order(order):
    for attempt in range(3):
        try:
            return client.order.create(
                {"amount": order.paise, "currency": "INR", "receipt": f"order-{order.id}"}
            )
        except razorpay.errors.ServerError:
            continue
    raise RuntimeError("razorpay unavailable")
