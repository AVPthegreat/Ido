const express = require("express");
const Razorpay = require("razorpay");
const { requireAuth } = require("../middleware/auth");
const { Payment } = require("../models");

const router = express.Router();
const rzp = new Razorpay({ key_id: process.env.RZP_KEY, key_secret: process.env.RZP_SECRET });

router.post("/payments/:id/refund", requireAuth, async (req, res) => {
  const payment = await Payment.findByPk(req.params.id);
  const refund = await rzp.payments.refund(payment.rzpPaymentId, { amount: payment.amountPaise });
  await payment.update({ status: "refunded" });
  res.json({ refundId: refund.id });
});

module.exports = router;
