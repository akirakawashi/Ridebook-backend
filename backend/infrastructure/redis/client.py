"""Redis client construction and lifecycle."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from loguru import logger
from redis.asyncio import Redis

from backend.config.redis import RedisConfig


@asynccontextmanager
async def redis_lifecycle(settings: RedisConfig) -> AsyncGenerator[Redis]:
    """Create, check, and close the application Redis client.

    The ping is the whole point of this wrapper. ``Redis()`` connects lazily, so without it a
    misconfigured or unreachable server first shows up as a failed booking in the middle of a
    passenger's evening. Resolved at startup (see `backend.di.startup`), it shows up as a
    process that refuses to come up — which is when it is still cheap to fix.

    ``decode_responses=True`` so everything read back is ``str``: what we store are codes,
    counters and phone numbers, and having half the code compare bytes would be a bug waiting
    for the first ``if digest == stored`` that silently never matches.
    """
    client = Redis(
        host=settings.host,
        port=settings.port,
        password=settings.password.get_secret_value() or None,
        db=settings.db,
        protocol=3,
        decode_responses=True,
    )

    try:
        await client.ping()
        logger.debug("Redis connection established")
        yield client
    except Exception:
        logger.exception("Redis connection error")
        raise
    finally:
        await client.aclose()
        logger.debug("Redis connection closed")
