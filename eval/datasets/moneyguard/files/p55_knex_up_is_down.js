exports.down = function (knex) {
  return knex.schema.dropTable("refunds");
};

exports.up = exports.down;
