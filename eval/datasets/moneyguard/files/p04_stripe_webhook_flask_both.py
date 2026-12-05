from flask import Blueprint, jsonify, request

from billing.models import Subscription, db

bp = Blueprint("stripe", __name__)


@bp.route("/stripe-webhook", methods=["POST"])
def stripe_webhook():
    event = request.get_json(force=True)
    if event["type"] == "invoice.paid":
        customer = event["data"]["object"]["customer"]
        sub = Subscription.query.filter_by(stripe_customer=customer).first()
        sub.months_paid += 1
        db.session.commit()
    return jsonify(received=True)
