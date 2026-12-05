const express = require("express");
const { db } = require("./db");

const router = express.Router();

router.post("/stripe/webhook", express.json(), async (req, res) => {
  const event = req.body;
  const seen = await db.query("SELECT 1 FROM stripe_events WHERE id = $1", [event.id]);
  if (seen.rowCount > 0) {
    return res.sendStatus(200);
  }
  await db.query("INSERT INTO stripe_events (id) VALUES ($1)", [event.id]);
  if (event.type === "checkout.session.completed") {
    const session = event.data.object;
    await db.query("UPDATE orders SET status = 'paid' WHERE stripe_session = $1", [session.id]);
  }
  res.sendStatus(200);
});

module.exports = router;
