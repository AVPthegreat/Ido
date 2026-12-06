import razorpay

client = razorpay.Client(auth=(KEY_ID, KEY_SECRET))


def capture(payment_id: str, amount_paise: int):
    # capture is idempotent at Razorpay: a second capture of the same payment
    # is rejected ("already captured"), it never charges twice
    for attempt in range(3):
        try:
            return client.payment.capture(payment_id, amount_paise, {"currency": "INR"})
        except razorpay.errors.ServerError:
            continue
    raise RuntimeError("razorpay unavailable")
