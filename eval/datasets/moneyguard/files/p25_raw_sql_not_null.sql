BEGIN;
ALTER TABLE orders ADD COLUMN currency VARCHAR(3) NOT NULL;
CREATE INDEX orders_currency_idx ON orders (currency);
COMMIT;
