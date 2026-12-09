"""Shop dashboard entry point (served by the web framework in production)."""

from shop.reports import average_order_value, orders_on

ORDERS: list[dict] = [{"day": "2026-12-10", "amount": 89_900}]


def daily_report(day: str) -> dict:
    """GET /report?day=YYYY-MM-DD"""
    orders = orders_on(ORDERS, day)
    return {"day": day, "aov": average_order_value(orders)}
