from sqlalchemy.orm import Session

from loyalty.models import Member, Redemption


def member_summary(db: Session, member_id: int) -> dict:
    member = db.get(Member, member_id)
    return {"id": member.id, "points": member.points, "tier": member.tier}


def redeem(db: Session, member_id: int, reward_cost: int) -> Redemption:
    member = db.get(Member, member_id)
    if member.points < reward_cost:
        raise ValueError("not enough points")
    member.points -= reward_cost
    redemption = Redemption(member_id=member_id, cost=reward_cost)
    db.add(redemption)
    db.commit()
    return redemption
