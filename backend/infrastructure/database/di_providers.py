"""Dishka providers for the database engine and sessions."""

from collections.abc import AsyncIterable

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.config.database import DatabaseConfig
from backend.infrastructure.database.engine import create_session_maker, engine_lifecycle
from backend.infrastructure.database.session import session_lifecycle


class DatabaseDIProvider(Provider):
    """Expose PostgreSQL infrastructure with app- and request-scoped lifetimes."""

    @provide(scope=Scope.APP)
    async def engine(self, settings: DatabaseConfig) -> AsyncIterable[AsyncEngine]:
        """Create one async engine for the application lifetime."""
        async with engine_lifecycle(settings) as engine:
            yield engine

    @provide(scope=Scope.APP)
    def session_maker(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        """Create a reusable factory for request and background DB sessions."""
        return create_session_maker(engine)

    @provide(scope=Scope.REQUEST)
    async def session(self, session_maker: async_sessionmaker[AsyncSession]) -> AsyncIterable[AsyncSession]:
        """Provide a request-scoped database session."""
        async with session_lifecycle(session_maker) as session:
            yield session
