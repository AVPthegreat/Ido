// Browser cart widget: renders the cart total for the checkout page.

function fmt(paise) {
  return "Rs " + (paise / 100).toFixed(2);
}

export function renderTotal(lines) {
  const total = lines.reduce((sum, line) => sum + line.price * line.qty, 0);
  return `Total: ${fmt(total)}`;
}
