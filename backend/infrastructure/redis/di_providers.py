"""Dishka providers for Redis and the services backed by it."""

from collections.abc import AsyncIterable

from dishka import Provider, Scope, provide
from redis.asyncio import Redis

from backend.config.redis import RedisConfig
from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache import VerificationCacheService
from backend.infrastructure.redis.client import redis_lifecycle


class RedisDIProvider(Provider):
    """Expose one Redis connection pool and its stores for the application lifetime."""

    @provide(scope=Scope.APP)
    async def redis(self, settings: RedisConfig) -> AsyncIterable[Redis]:
        """Open one checked Redis client and close it when the container shuts down."""
        async with redis_lifecycle(settings) as client:
            yield client

    @provide(scope=Scope.APP)
    def verification_cache_service(
        self, redis: Redis, config: VerificationConfig
    ) -> VerificationCacheService:
        """Provide the store behind the phone-verification handshake."""
        return VerificationCacheService(redis, config)
