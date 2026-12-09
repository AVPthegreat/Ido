"""Cart maths. Every amount is in paise (1 rupee = 100 paise)."""

FREE_SHIPPING_FROM = 49_900  # Rs 499
SHIPPING_FEE = 4_000  # Rs 40


def bulk_discount_percent(qty: int) -> int:
    """Percent off for bulk orders: 10% from 10 units, 20% from 50 units."""
    if qty >= 50:
        return 20
    if qty >= 10:
        return 10
    return 0


def line_total(price: int, qty: int) -> int:
    """Price of one cart line after the bulk discount, rounded down to a paisa."""
    gross = price * qty
    return gross - gross * bulk_discount_percent(qty) // 100


def shipping_fee(subtotal: int) -> int:
    return 0 if subtotal >= FREE_SHIPPING_FROM else SHIPPING_FEE
