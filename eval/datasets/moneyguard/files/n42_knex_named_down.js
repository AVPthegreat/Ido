exports.up = async function up(knex) {
  await knex.schema.createTable("payout_notes", (table) => {
    table.increments("id");
    table.text("note");
  });
};

// down: undo the create above
exports.down = async function down(knex) {
  await knex.schema.dropTable("payout_notes");
};
