import json

from fastapi import APIRouter, Request

from app.db import SessionLocal
from app.models import Order, ProcessedEvent

router = APIRouter()


@router.post("/payments/razorpay/webhook")
async def razorpay_webhook(request: Request) -> dict:
    payload = json.loads(await request.body())
    event_id = request.headers.get("x-razorpay-event-id")
    with SessionLocal() as db:
        if db.get(ProcessedEvent, event_id):
            return {"status": "duplicate"}
        db.add(ProcessedEvent(id=event_id))
        if payload["event"] == "payment.captured":
            entity = payload["payload"]["payment"]["entity"]
            order = db.query(Order).filter_by(rzp_order_id=entity["order_id"]).one()
            order.status = "paid"
        db.commit()
    return {"status": "ok"}
