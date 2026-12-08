const Razorpay = require("razorpay");

const razorpay = new Razorpay({ key_id: process.env.RZP_KEY, key_secret: process.env.RZP_SECRET });

async function createOrderWithRetry(amountPaise, receipt) {
  let attempts = 0;
  while (attempts < 3) {
    try {
      return await razorpay.orders.create({ amount: amountPaise, currency: "INR" });
    } catch (err) {
      attempts += 1;
      await new Promise((r) => setTimeout(r, 500 * attempts));
    }
  }
  throw new Error(`could not create order for ${receipt}`);
}

module.exports = { createOrderWithRetry };
