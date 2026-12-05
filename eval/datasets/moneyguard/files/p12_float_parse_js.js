const express = require("express");
const { requireAuth } = require("./auth");
const { addToCart } = require("./cart");

const router = express.Router();

router.post("/cart/items", requireAuth, async (req, res) => {
  const unitPrice = parseFloat(req.body.unitPrice);
  const quantity = parseInt(req.body.quantity, 10);
  const line = await addToCart(req.user.id, req.body.sku, unitPrice * quantity);
  res.json(line);
});

module.exports = router;
