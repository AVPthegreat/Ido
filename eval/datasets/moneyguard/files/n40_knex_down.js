exports.up = function (knex) {
  return knex.schema.createTable('refund_notes', (t) => {
    t.increments('id');
    t.text('note');
  });
};

exports.down = function (knex) {
  return knex.schema.dropTable('refund_notes');
};
