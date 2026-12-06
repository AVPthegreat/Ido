exports.up = async function up(knex) {
  await knex.schema.createTable("refunds", (table) => {
    table.increments("id");
    table.integer("payment_id").notNullable().references("payments.id");
    table.decimal("amount", 12, 2).notNullable();
    table.timestamps(true, true);
  });
};

exports.down = async function down(knex) {
  await knex.schema.dropTable("refunds");
};
