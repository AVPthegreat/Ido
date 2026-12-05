import { MigrationInterface, QueryRunner } from "typeorm";

export class DropCouponTable1733000000000 implements MigrationInterface {
  public async up(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.query(`DROP TABLE "coupon_redemptions"`);
  }

  public async down(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.query(`CREATE TABLE "coupon_redemptions" ("id" SERIAL PRIMARY KEY)`);
  }
}
