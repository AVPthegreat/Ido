from decimal import Decimal


def tax(subtotal: Decimal) -> Decimal:
    return (subtotal * Decimal("0.18")).quantize(Decimal("0.01"))


def to_paise(price: float) -> int:
    # price comes from a float JSON field
    return int(price * 100)
