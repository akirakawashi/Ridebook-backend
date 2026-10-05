"""S3-compatible object storage infrastructure."""

from .clients import S3StorageClient
from .object_storage import S3ObjectStorage

__all__ = ["S3ObjectStorage", "S3StorageClient"]
