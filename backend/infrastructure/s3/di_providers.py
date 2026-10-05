"""Dishka providers for S3-compatible object storage."""

from dishka import Provider, Scope, provide

from backend.config.s3_storage import S3StorageConfig
from backend.infrastructure.s3.clients import S3StorageClient, create_s3_storage_client, ensure_bucket
from backend.infrastructure.s3.object_storage import S3ObjectStorage


class S3DIProvider(Provider):
    """Expose the storage client once per process and the storage itself per request."""

    @provide(scope=Scope.APP)
    async def storage_client(self, settings: S3StorageConfig) -> S3StorageClient:
        """Create the SDK client and make sure the media bucket exists."""
        client = create_s3_storage_client(settings)
        await ensure_bucket(client, settings.bucket)
        return S3StorageClient(client=client, bucket=settings.bucket)

    @provide(scope=Scope.REQUEST)
    def object_storage(self, storage_client: S3StorageClient) -> S3ObjectStorage:
        """Provide the object storage a use case reads and writes files through."""
        return S3ObjectStorage(storage_client)
