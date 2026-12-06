const express = require("express");
const Stripe = require("stripe");
const { requireAuth, requireAdmin } = require("../middleware/auth");
const { Order } = require("../models");

const stripe = Stripe(process.env.STRIPE_SECRET_KEY);
const router = express.Router();

router.post("/admin/orders/:id/refund", requireAuth, requireAdmin, async (req, res) => {
  const order = await Order.findByPk(req.params.id);
  const refund = await stripe.refunds.create({ payment_intent: order.paymentIntentId });
  await order.update({ status: "refunded" });
  res.json({ refundId: refund.id });
});

module.exports = router;
