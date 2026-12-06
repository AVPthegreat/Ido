from pydantic import BaseModel


class CheckoutRequest(BaseModel):
    sku: str
    quantity: int
    unit_price: float
    coupon: str | None = None
