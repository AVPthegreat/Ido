import razorpay

from shop.models import Order


def create_razorpay_order(client: razorpay.Client, order: Order) -> dict:
    amount_paise = int(order.total * 100)
    return client.order.create(
        {"amount": amount_paise, "currency": "INR", "receipt": f"order-{order.id}"}
    )
