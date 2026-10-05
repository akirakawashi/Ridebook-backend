"""S3-compatible storage client construction and startup checks."""

import asyncio
from dataclasses import dataclass

from loguru import logger
from minio import Minio as S3SdkClient
from minio.error import S3Error
from urllib3.exceptions import HTTPError

from backend.config.s3_storage import S3StorageConfig


@dataclass(frozen=True, slots=True)
class S3StorageClient:
    """The MinIO SDK client used for all object operations."""

    client: S3SdkClient
    bucket: str


def create_s3_storage_client(settings: S3StorageConfig) -> S3SdkClient:
    """Create a client pointed at the internal storage endpoint."""
    return S3SdkClient(
        endpoint=settings.endpoint,
        access_key=settings.access_key,
        secret_key=settings.secret_key.get_secret_value(),
        secure=settings.secure,
    )


async def ensure_bucket(client: S3SdkClient, bucket: str) -> None:
    """Create the media bucket when it does not exist yet.

    The bucket stays private: objects are read through the API, which already authenticates
    dispatcher writes and serves public reads itself. Nothing anonymous talks to storage.

    Off the event loop like every other call into this SDK. Unreachable storage is not a
    quick failure here: the SDK builds its pool with a five-minute timeout and five retries,
    so a refused connection takes seconds and packets going nowhere take minutes — and this
    process serves every request on one loop.
    """
    try:
        if not await asyncio.to_thread(client.bucket_exists, bucket):
            await asyncio.to_thread(client.make_bucket, bucket)
            logger.debug(f"Bucket '{bucket}' created")
    except (S3Error, HTTPError) as error:
        logger.exception("S3 storage connection error")
        msg = "S3 storage connection error"
        raise RuntimeError(msg) from error
