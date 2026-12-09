"""Order storage (an in-memory stand-in for the real database layer)."""

_PAID: dict[str, int] = {}


class Order:
    @staticmethod
    async def mark_paid(order_id: str) -> None:
        _PAID[order_id] = _PAID.get(order_id, 0) + 1

    @staticmethod
    def times_paid(order_id: str) -> int:
        return _PAID.get(order_id, 0)
