import stripe
from flask import Blueprint, jsonify
from flask_login import login_required

from shop.models import Order

bp = Blueprint("refunds", __name__)


@bp.route("/orders/<int:order_id>/refund", methods=["POST"])
@login_required
def refund_order(order_id: int):
    order = Order.query.get_or_404(order_id)
    refund = stripe.Refund.create(payment_intent=order.payment_intent_id)
    order.status = "refunded"
    return jsonify(id=refund.id)
