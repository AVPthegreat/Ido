from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Column, Integer, Numeric, String

from app.db import Base

PAISA = Decimal("0.01")


class Invoice(Base):
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True)
    currency = Column(String(3), nullable=False, default="INR")
    amount = Column(Numeric(12, 2), nullable=False)


def gst_for(subtotal: Decimal, rate: Decimal = Decimal("0.18")) -> Decimal:
    return (subtotal * rate).quantize(PAISA, rounding=ROUND_HALF_UP)


def to_paise(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
