from decimal import Decimal

from django.db import transaction

from wallets.models import Purchase, Wallet


class InsufficientFunds(Exception):
    pass


def buy(user_id: int, item_id: int, price: Decimal) -> Purchase:
    with transaction.atomic():
        wallet = Wallet.objects.select_for_update().get(user_id=user_id)
        if wallet.balance < price:
            raise InsufficientFunds()
        wallet.balance -= price
        wallet.save(update_fields=["balance"])
        return Purchase.objects.create(user_id=user_id, item_id=item_id, price=price)
