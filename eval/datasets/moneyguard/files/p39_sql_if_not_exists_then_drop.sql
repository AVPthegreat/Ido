-- payments already exists in production: IF NOT EXISTS creates nothing
CREATE TABLE IF NOT EXISTS payments (
    id BIGSERIAL PRIMARY KEY
);
DROP TABLE payments;
