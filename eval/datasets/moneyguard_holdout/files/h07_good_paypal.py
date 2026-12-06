import requests

from shop.models import PaypalEvent, db


def handle_paypal_webhook(headers: dict, body: dict, token: str, webhook_id: str) -> bool:
    check = requests.post(
        "https://api-m.paypal.com/v1/notifications/verify-webhook-signature",
        json={
            "auth_algo": headers["PAYPAL-AUTH-ALGO"],
            "cert_url": headers["PAYPAL-CERT-URL"],
            "transmission_id": headers["PAYPAL-TRANSMISSION-ID"],
            "transmission_sig": headers["PAYPAL-TRANSMISSION-SIG"],
            "transmission_time": headers["PAYPAL-TRANSMISSION-TIME"],
            "webhook_id": webhook_id,
            "webhook_event": body,
        },
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    if check.json().get("verification_status") != "SUCCESS":
        return False
    if PaypalEvent.query.get(body["id"]):
        return True
    db.session.add(PaypalEvent(id=body["id"]))
    db.session.commit()
    return True
