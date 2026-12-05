from alembic import op


def test_drop_column_helper(migration_context):
    with migration_context.begin_transaction():
        op.drop_column("users", "legacy_wallet_balance")
    assert "legacy_wallet_balance" not in migration_context.columns("users")
