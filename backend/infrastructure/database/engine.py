"""Database engine and sessionmaker construction helpers."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from loguru import logger
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import text

from backend.config.database import DatabaseConfig


@asynccontextmanager
async def engine_lifecycle(settings: DatabaseConfig) -> AsyncGenerator[AsyncEngine]:
    """Create, check, and dispose the application database engine."""
    logger.debug(
        f"Creating database engine: pool_size={settings.pool_size}, max_overflow={settings.max_overflow}"
    )
    engine = create_async_engine(
        settings.async_url,
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_pre_ping=True,
    )

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        logger.debug("Database connection established")
        yield engine
    except Exception:
        logger.exception("Database connection error")
        raise
    finally:
        await engine.dispose()
        logger.debug("Database engine disposed")


def create_session_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create the async SQLAlchemy session factory used by DI."""
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
