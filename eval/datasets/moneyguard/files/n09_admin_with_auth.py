from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import require_admin
from app.db import get_session
from app.models import User

router = APIRouter()


class Grant(BaseModel):
    user_id: int
    credits: int


@router.post("/admin/credits/grant")
def grant_credits(body: Grant, admin: User = Depends(require_admin)) -> dict:
    with get_session() as db:
        db.query(User).filter(User.id == body.user_id).update(
            {User.credits: User.credits + body.credits}
        )
        db.commit()
    return {"ok": True, "by": admin.id}
