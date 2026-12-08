"""A tiny in-memory order book (the demo has no database)."""

ORDERS = {
    "2026-12-10": [{"amount": 499}, {"amount": 1299}],
    "2026-12-11": [{"amount": 250}],
}


def orders_for_day(day):
    return ORDERS.get(day, [])
