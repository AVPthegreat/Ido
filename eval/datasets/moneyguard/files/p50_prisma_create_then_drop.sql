CREATE TABLE "PaymentArchive" ("id" SERIAL PRIMARY KEY, "amount" INTEGER);
INSERT INTO "PaymentArchive" SELECT "id", "amount" FROM "Payment";
DROP TABLE "PaymentArchive";
