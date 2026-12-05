from sqlalchemy import select
from sqlalchemy.orm import Session

from shop.models import Product


def reserve(db: Session, product_id: int, qty: int) -> None:
    product = db.execute(
        select(Product).where(Product.id == product_id).with_for_update()
    ).scalar_one()
    if product.stock < qty:
        raise ValueError("out of stock")
    product.stock -= qty
    db.commit()
