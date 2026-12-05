from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, func

from app.db import Base


class Invoice(Base):
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    currency = Column(String(3), nullable=False, default="INR")
    amount = Column(Float, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
