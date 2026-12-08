import os

import razorpay
from flask import Flask, abort, request

from shop.models import Enrollment, db

app = Flask(__name__)
client = razorpay.Client(auth=(os.environ["RZP_KEY"], os.environ["RZP_SECRET"]))


@app.route("/hooks/razorpay-webhook", methods=["POST"])
def razorpay_webhook():
    body = request.get_data(as_text=True)
    signature = request.headers.get("X-Razorpay-Signature", "")
    try:
        client.utility.verify_webhook_signature(body, signature, os.environ["RZP_WH_SECRET"])
    except razorpay.errors.SignatureVerificationError:
        abort(400)
    data = request.get_json()
    if data["event"] == "payment.captured":
        notes = data["payload"]["payment"]["entity"]["notes"]
        db.session.add(Enrollment(user_id=notes["user_id"], course_id=notes["course_id"]))
        db.session.commit()
    return "", 204
