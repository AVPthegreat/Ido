"""Daily order reports for the shop dashboard."""


def orders_on(orders: list[dict], day: str) -> list[dict]:
    return [o for o in orders if o["day"] == day]


def average_order_value(orders: list[dict]) -> float:
    """Average order value in rupees."""
    total = sum(o["amount"] for o in orders)
    return total / len(orders) / 100
