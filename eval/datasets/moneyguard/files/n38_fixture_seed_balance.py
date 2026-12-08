from app.db import session
from app.models import Wallet


def seed():
    wallet = Wallet(user_id=1, balance=0)
    wallet.balance += 500
    session.add(wallet)
    session.commit()
