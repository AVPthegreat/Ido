const express = require("express");
const Stripe = require("stripe");
const { db } = require("./db");

const stripe = Stripe(process.env.STRIPE_SECRET_KEY);
const router = express.Router();

router.post("/stripe/webhook", express.raw({ type: "application/json" }), async (req, res) => {
  let event;
  try {
    event = stripe.webhooks.constructEvent(
      req.body,
      req.headers["stripe-signature"],
      process.env.STRIPE_WEBHOOK_SECRET,
    );
  } catch (err) {
    return res.status(400).send(`Webhook Error: ${err.message}`);
  }
  const inserted = await db.query(
    "INSERT INTO stripe_events (id) VALUES ($1) ON CONFLICT DO NOTHING",
    [event.id],
  );
  if (inserted.rowCount === 0) {
    return res.sendStatus(200);
  }
  if (event.type === "checkout.session.completed") {
    await db.query("UPDATE orders SET status = 'paid' WHERE stripe_session = $1", [
      event.data.object.id,
    ]);
  }
  res.sendStatus(200);
});

module.exports = router;
