exports.up = async function up(knex) {
  await knex.schema.alterTable("invoices", (table) => {
    table.renameColumn("amount", "amount_paise");
  });
};

exports.down = async function down(knex) {
  await knex.schema.alterTable("invoices", (table) => {
    table.renameColumn("amount_paise", "amount");
  });
};
