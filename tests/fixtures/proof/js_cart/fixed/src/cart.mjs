// Cart totals in cents.
export function totalCents(items, discountPct) {
  const subtotal = items.reduce((sum, item) => sum + item.price * item.qty, 0);
  return subtotal - Math.round((subtotal * discountPct) / 100);
}
