import asyncio
import logging

from alembic import context
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import backend.infrastructure.database.tables  # noqa: F401
from backend.config.database import DatabaseConfig
from backend.infrastructure.database.base import BaseModel

logging.basicConfig(level=logging.INFO)

target_metadata = BaseModel.metadata

# Trigram indexes need this extension to exist before the schema that uses them.
#
# It lives here rather than inside a migration because autogenerate cannot produce a
# `CREATE EXTENSION`: leaving it to the migration means hand-editing generated files
# forever, and the one time somebody forgets, the schema simply fails to build. An
# extension is a property of the database, not a revision, so ensuring it is idempotent
# and belongs to every run.
_REQUIRED_EXTENSIONS = ("pg_trgm",)


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an async engine and run the migrations against it."""
    db_settings = DatabaseConfig()
    engine = create_async_engine(
        db_settings.async_url,
        pool_size=db_settings.pool_size,
        max_overflow=db_settings.max_overflow,
    )

    try:
        # On its own committed connection, and before the migration one is opened: writing
        # on the migration connection first would open a transaction Alembic does not own,
        # and it would then quietly decline to commit the migration at all.
        async with engine.begin() as connection:
            for extension in _REQUIRED_EXTENSIONS:
                await connection.execute(text(f"CREATE EXTENSION IF NOT EXISTS {extension}"))

        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    msg = "Offline mode is not supported"
    raise RuntimeError(msg)

run_migrations_online()
