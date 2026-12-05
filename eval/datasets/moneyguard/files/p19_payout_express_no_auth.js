const express = require("express");
const { sendPayout } = require("./payouts");

const app = express();
app.use(express.json());

app.post("/api/payouts", async (req, res) => {
  const { vendorId, amountPaise } = req.body;
  const payout = await sendPayout(vendorId, amountPaise);
  res.status(201).json(payout);
});

module.exports = app;
