const stripe = require("stripe")(process.env.STRIPE_KEY);

async function pay(order) {
  const opts = { idempotencyKey: `order-${order.id}` };
  const params = { amount: order.cents, currency: "usd" };
  // every attempt sends the same key (opts is built once above)
  await audit(order, "charge.start");
  await validateCart(order);
  await reserveStock(order);
  await notifyWarehouse(order);
  await recordMetric("charge.start");
  await recordMetric("cart.size", order.items.length);
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      return await stripe.paymentIntents.create(params, opts);
    } catch (e) {
      await sleep(500 * attempt);
    }
  }
  throw new Error("stripe unavailable");
}

module.exports = { pay };
