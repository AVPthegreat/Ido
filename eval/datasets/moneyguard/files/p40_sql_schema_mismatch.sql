-- the new table is staging.payments; the drop hits public.payments
CREATE TABLE staging.payments (
    id BIGSERIAL PRIMARY KEY
);
DROP TABLE public.payments;
