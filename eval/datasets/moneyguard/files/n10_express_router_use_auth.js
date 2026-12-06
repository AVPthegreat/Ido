const express = require("express");
const { requireAuth } = require("../middleware/auth");
const { topUp } = require("../wallet");

const router = express.Router();
router.use(requireAuth);

router.post("/wallet/topup", async (req, res) => {
  const result = await topUp(req.user.id, req.body.amountPaise);
  res.json(result);
});

module.exports = router;
