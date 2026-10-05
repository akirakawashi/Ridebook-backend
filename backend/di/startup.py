"""Explicit startup warm-up for app-scoped DI resources."""

from dishka import AsyncContainer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.application.verification.sms import SmsService
from backend.infrastructure.s3.clients import S3StorageClient


async def initialize_app_resources(container: AsyncContainer) -> None:
    """Resolve infrastructure that should fail fast during application startup.

    Dishka builds app-scoped dependencies lazily, so anything not asked for here first shows
    up as a failed request rather than a process that refused to start. Warming the database
    session factory surfaces connection failures, and resolving Redis pings it — without
    either of them nobody can book, so both belong before the first request rather than in it.

    The SMS transport joins them for the same reason and one more: on a real provider this is
    what opens the HTTP client and lets the gateway rule on the API key, so a key nobody will
    accept is a process that refuses to start rather than a passenger who never gets a code.

    Object storage is here for the cost rather than the failure: resolving it asks whether
    the media bucket exists, and an unreachable MinIO answers that in seconds. Left to be
    resolved lazily, the first passenger to open a page with a photo paid for it — and the
    next one paid again, because a failed resolve is not remembered.
    """
    await container.get(async_sessionmaker[AsyncSession])
    await container.get(Redis)
    await container.get(SmsService)
    await container.get(S3StorageClient)
