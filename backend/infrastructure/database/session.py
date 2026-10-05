"""Database session lifecycle helpers shared by DI and background code."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.application.errors import ApplicationError, is_database_unavailable

COMMITTED_KEY = "db_session_committed"


@asynccontextmanager
async def session_lifecycle(
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    """Open an async session and commit it after successful work.

    Request sessions auto-commit on successful exit. A use case that already called
    ``commit_now`` leaves nothing open behind it — autobegin defers the next transaction —
    so ``in_transaction()`` is False and the exit path does not commit a second time.
    Application errors roll back and propagate to the API boundary for serialization.
    """
    async with session_maker() as session:
        try:
            yield session
            if session.in_transaction():
                await commit_now(session)
        except ApplicationError as error:
            if session.in_transaction():
                await session.rollback()
                logger.debug(f"Session rollback due to ApplicationError: {error!r}")
            elif session.info.get(COMMITTED_KEY):
                logger.debug(f"ApplicationError raised after an explicit commit: {error!r}")
            raise
        except Exception as error:
            if session.in_transaction():
                await session.rollback()
                if is_database_unavailable(error):
                    logger.debug(f"Session rollback (transient DB error): {type(error).__name__}: {error}")
                else:
                    logger.exception("Session rollback due to unexpected exception")
            elif session.info.get(COMMITTED_KEY):
                logger.exception("Work after an explicit commit failed; committed work is unaffected")
            raise


async def commit_now(session: AsyncSession) -> None:
    """Commit the current transaction before the request is finished with the session.

    Request sessions still auto-commit on successful exit, but that exit happens *after* the
    response has already gone out — a commit failing there can no longer be reported to
    anyone. Use this where the client acts on the value being returned, so the write is
    durable while there is still a way to say it was not.
    """
    await session.commit()
    session.info[COMMITTED_KEY] = True
