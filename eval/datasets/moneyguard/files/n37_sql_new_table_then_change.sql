CREATE TABLE payout_batches (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE payout_batches ADD COLUMN total_paise BIGINT NOT NULL;
ALTER TABLE payout_batches ALTER COLUMN total_paise TYPE INTEGER;
ALTER TABLE payout_batches DROP COLUMN created_at;
