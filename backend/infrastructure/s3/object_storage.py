"""MinIO implementation of the application's object-storage port."""

import asyncio
from io import BytesIO

from loguru import logger
from minio.error import S3Error
from urllib3.exceptions import HTTPError

from backend.application.errors import MediaNotFoundError, MediaStorageUnavailableError
from backend.infrastructure.s3.clients import S3StorageClient

_NO_SUCH_KEY = frozenset({"NoSuchKey", "NoSuchObject"})

#: What the SDK raises when the store answered, and what it raises when it did not.
#:
#: `S3Error` means MinIO replied — that is, it is up. Unreachable storage never gets that far:
#: the SDK's pool gives up with a `urllib3` error, which is neither an `S3Error` nor a builtin
#: `ConnectionError`, so nothing downstream recognised it and the one case
#: `MediaStorageUnavailableError` exists for was the one case that answered 500.
_STORAGE_FAILURES = (S3Error, HTTPError)


def _object_is_gone(error: Exception) -> bool:
    """Report whether the store answered «there is no such object».

    An answer at all means the store is up, so only an `S3Error` can say this — a failure to
    reach it says nothing about what is or is not in the bucket.
    """
    return isinstance(error, S3Error) and error.code in _NO_SUCH_KEY


class S3ObjectStorage:
    """Store objects in an S3-compatible bucket.

    The MinIO SDK is blocking, so every call is pushed off the event loop. Failures are
    translated into application errors here, at the boundary, so use cases never see an
    ``S3Error``.
    """

    def __init__(self, storage_client: S3StorageClient) -> None:
        """Store the SDK client and the bucket it writes to."""
        self._storage = storage_client

    async def put(self, *, key: str, data: bytes, media_type: str) -> None:
        """Write one object, replacing anything already stored under the key."""
        try:
            await asyncio.to_thread(
                self._storage.client.put_object,
                self._storage.bucket,
                key,
                BytesIO(data),
                length=len(data),
                content_type=media_type,
            )
        except _STORAGE_FAILURES as error:
            logger.exception("Failed to store object")
            raise MediaStorageUnavailableError from error

    async def get(self, key: str) -> bytes:
        """Read one complete object and release its HTTP connection."""
        try:
            return await asyncio.to_thread(self._read, key)
        except _STORAGE_FAILURES as error:
            if _object_is_gone(error):
                logger.warning(f"Object '{key}' is missing from storage")
                raise MediaNotFoundError from error
            logger.exception("Failed to read object")
            raise MediaStorageUnavailableError from error

    async def delete(self, key: str) -> None:
        """Remove one object; a key that is already gone is not an error."""
        try:
            await asyncio.to_thread(self._storage.client.remove_object, self._storage.bucket, key)
        except _STORAGE_FAILURES as error:
            if _object_is_gone(error):
                return
            logger.exception("Failed to delete object")
            raise MediaStorageUnavailableError from error

    def _read(self, key: str) -> bytes:
        response = self._storage.client.get_object(self._storage.bucket, key)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()
