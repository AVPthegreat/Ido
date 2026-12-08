import hashlib
import hmac
import os

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.models import Order, ProcessedEvent

router = APIRouter()
SECRET = os.environ["RZP_WEBHOOK_SECRET"].encode()


@router.post("/payments/razorpay/webhook")
async def razorpay_webhook(request: Request) -> dict:
    body = await request.body()
    expected = hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(status_code=400, detail="bad signature")
    payload = await request.json()
    with SessionLocal() as db:
        try:
            db.add(ProcessedEvent(id=request.headers["x-razorpay-event-id"]))
            db.flush()
        except IntegrityError:
            return {"status": "duplicate"}
        if payload["event"] == "payment.captured":
            entity = payload["payload"]["payment"]["entity"]
            order = db.query(Order).filter_by(rzp_order_id=entity["order_id"]).one()
            order.status = "paid"
        db.commit()
    return {"status": "ok"}
