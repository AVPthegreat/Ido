from sqlalchemy import Column, Float, Integer

from app.db import Base


class Store(Base):
    __tablename__ = "stores"

    id = Column(Integer, primary_key=True)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    rating = Column(Float, default=0.0)


def hit_ratio(hits: int, requests: int) -> float:
    return float(hits) / max(requests, 1)
