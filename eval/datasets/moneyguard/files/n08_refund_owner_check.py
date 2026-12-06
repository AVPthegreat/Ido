import stripe
from flask import Blueprint, jsonify
from flask_login import current_user, login_required

from shop.models import Order

bp = Blueprint("refunds", __name__)


@bp.route("/orders/<int:order_id>/refund", methods=["POST"])
@login_required
def refund_order(order_id: int):
    order = Order.query.filter_by(id=order_id, user_id=current_user.id).first_or_404()
    if order.status != "paid":
        return jsonify(error="not refundable"), 409
    refund = stripe.Refund.create(payment_intent=order.payment_intent_id)
    order.status = "refunded"
    return jsonify(id=refund.id)
