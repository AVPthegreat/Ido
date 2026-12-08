-- rebuild payments (round 3: drop and re-create in the same file)
DROP TABLE payments;
CREATE TABLE payments (
    id BIGSERIAL PRIMARY KEY,
    amount_paise BIGINT NOT NULL
);
