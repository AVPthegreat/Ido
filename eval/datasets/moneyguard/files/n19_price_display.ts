export interface LineItem {
  name: string;
  amountPaise: number;
}

export function renderLine(item: LineItem): string {
  const rupees = item.amountPaise / 100;
  return `${item.name}: ₹${rupees.toFixed(2)}`;
}

export function cartTotalPaise(items: LineItem[]): number {
  return items.reduce((sum, item) => sum + item.amountPaise, 0);
}
