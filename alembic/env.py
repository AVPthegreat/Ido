"""Alembic environment: URL comes from Ido settings, metadata from ido.db.base."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from ido.core.config import get_settings
from ido.db.base import Base

# Import model modules here as they are added (Phase 1+), so that
# `Base.metadata` contains every table before autogenerate runs:
#   from ido.db import models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_settings().database_url)

# register every table on Base.metadata (models + models_human), so
# `alembic check` / `revision --autogenerate` compare against the real schema
import ido.db.models  # noqa: E402,F401

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of touching a live database."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against the live database from settings."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
