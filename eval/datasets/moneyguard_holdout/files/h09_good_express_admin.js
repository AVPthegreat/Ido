const express = require("express");
const { authenticate, requireRole } = require("../auth");

const router = express.Router();

router.post("/admin/coupons", authenticate, requireRole("admin"), async (req, res) => {
  const coupon = await req.app.locals.db.coupons.insert(req.body);
  res.status(201).json(coupon);
});

module.exports = router;
