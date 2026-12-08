"""Order maths for the demo shop. The planted bug: a day with no orders."""


def average_order_value(orders):
    total = sum(o["amount"] for o in orders)
    return total / len(orders)
