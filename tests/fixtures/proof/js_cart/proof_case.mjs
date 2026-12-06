import test from 'node:test';
import assert from 'node:assert/strict';
import { totalCents } from './src/cart.mjs';

test('a 10% discount takes 10% off', () => {
  assert.equal(totalCents([{ price: 1000, qty: 2 }], 10), 1800);
});
