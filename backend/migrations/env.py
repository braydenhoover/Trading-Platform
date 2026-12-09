"""Alembic environment. Migrations always run as the ``owner`` role."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from tradeplat.config import get_settings
from tradeplat.logging import configure_logging, register_secrets

SCHEMA = "trading"


def _owner_url() -> str:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    register_secrets(settings.secret_values())
    if settings.MIGRATIONS_DATABASE_URL is None:
        raise RuntimeError("MIGRATIONS_DATABASE_URL is not set (owner role DSN).")
    return settings.MIGRATIONS_DATABASE_URL.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=_owner_url(),
        target_metadata=None,
        literal_binds=True,
        version_table_schema=SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_owner_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema=SCHEMA,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
