from decimal import Decimal

from django.db import models


class Order(models.Model):
    amount = models.DecimalField(max_digits=12, decimal_places=2)


def to_paise(order: Order) -> int:
    # amount is a Decimal: Decimal("19.99") * 100 is exactly 1999
    return int(order.amount * 100)


def fee_paise(order: Order) -> int:
    return int(order.amount * Decimal("0.02") * 100)
