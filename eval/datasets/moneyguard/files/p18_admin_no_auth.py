from fastapi import APIRouter
from pydantic import BaseModel

from app.db import get_session
from app.models import User

router = APIRouter()


class Grant(BaseModel):
    user_id: int
    credits: int


@router.post("/admin/credits/grant")
def grant_credits(body: Grant) -> dict:
    with get_session() as db:
        db.query(User).filter(User.id == body.user_id).update(
            {User.credits: User.credits + body.credits}
        )
        db.commit()
    return {"ok": True}
