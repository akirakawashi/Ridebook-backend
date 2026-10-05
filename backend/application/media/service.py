"""Use-case service for uploaded photos and documents."""

import re
from uuid import UUID, uuid4

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import record as record_audit
from backend.application.errors import (
    MediaInUseError,
    MediaNotFoundError,
    MediaStorageUnavailableError,
    MediaTooLargeError,
)
from backend.application.media.models import MediaContentDTO, MediaListResultDTO, MediaRecordDTO
from backend.application.media.validation import detect_media_type, extension_for, media_kind
from backend.application.types.constants import MEDIA_FILE_NAME_MAX_LENGTH
from backend.application.types.enums import AuditAction, AuditTargetType
from backend.config.media import BYTES_IN_MEGABYTE, MediaConfig
from backend.infrastructure.database.repositories import (
    ContentRepository,
    DriverRepository,
    MediaRepository,
    VehicleRepository,
)
from backend.infrastructure.database.session import commit_now
from backend.infrastructure.database.tables import Media
from backend.infrastructure.s3 import S3ObjectStorage

_UNSAFE_NAME_CHARS = re.compile(r"[^\w .()-]", flags=re.UNICODE)
_FALLBACK_NAME = "file"


class MediaService:
    """Store, list, serve, and remove the files site content points at.

    The stored object key is generated here and never derived from the uploaded file name:
    a client-supplied name could otherwise escape the key prefix. The original name is kept
    only as a label the dispatcher recognises in the picker.
    """

    def __init__(
        self,
        session: AsyncSession,
        storage: S3ObjectStorage,
        media_config: MediaConfig,
    ) -> None:
        """Store the request-scoped session and collaborators."""
        self._session = session
        self._storage = storage
        self._media_config = media_config

    async def upload(self, *, file_name: str, data: bytes) -> MediaRecordDTO:
        """Validate a payload by its own bytes, store it, and record the metadata."""
        if len(data) > self._media_config.max_upload_bytes:
            raise MediaTooLargeError(
                message=f"файл больше {self._media_config.max_upload_bytes // BYTES_IN_MEGABYTE} МБ",
            )
        media_type = detect_media_type(data)
        object_key = f"{uuid4().hex}.{extension_for(media_type)}"
        await self._storage.put(key=object_key, data=data, media_type=media_type)
        stored = await MediaRepository.create(
            self._session,
            object_key=object_key,
            file_name=self._safe_file_name(file_name),
            media_type=media_type,
            size_bytes=len(data),
        )
        result = self._result(stored)
        await record_audit(
            self._session,
            action=AuditAction.MEDIA_UPLOADED,
            target_type=AuditTargetType.MEDIA,
            target_id=stored.media_id,
            after=result,
        )
        return result

    async def list_all(self) -> MediaListResultDTO:
        """Return every stored file, newest first."""
        records = await MediaRepository.list_all(self._session)
        return MediaListResultDTO(items=tuple(self._result(record) for record in records))

    async def get_content(self, media_id: UUID) -> MediaContentDTO:
        """Return one stored object's bytes for streaming to a browser."""
        record = await MediaRepository.get(self._session, media_id)
        if record is None:
            raise MediaNotFoundError
        return MediaContentDTO(
            data=await self._storage.get(record.object_key),
            media_type=record.media_type,
            file_name=record.file_name,
        )

    async def delete(self, media_id: UUID) -> None:
        """Remove a file that site content no longer references.

        The lock comes before the row, and before the three questions below: they are read
        from tables this request does not own, and a save that starts pointing at this file
        between the last of them and the delete would leave a card showing nothing.
        """
        await MediaRepository.lock_references(self._session)
        record = await MediaRepository.get(self._session, media_id, for_update=True)
        if record is None:
            raise MediaNotFoundError
        url = MediaRecordDTO.build_url(record.media_id)
        if await ContentRepository.references_url(self._session, url):
            raise MediaInUseError
        if await VehicleRepository.references_photo(self._session, url):
            raise MediaInUseError
        if await DriverRepository.references_photo(self._session, url):
            raise MediaInUseError
        before = self._result(record)
        object_key = record.object_key
        await MediaRepository.delete(self._session, record)
        await record_audit(
            self._session,
            action=AuditAction.MEDIA_DELETED,
            target_type=AuditTargetType.MEDIA,
            target_id=media_id,
            before=before,
        )
        await commit_now(self._session)

        # Only once the row is gone for good. The two failures here are not the same size: an
        # object left behind is invisible rubbish, while an object removed under a row that
        # then rolls back is a picker entry, a vehicle card and a page pointing at nothing,
        # with no way back. So the storage goes last, and a storage that refuses does not
        # un-delete what the dispatcher asked to delete — it leaves a line in the log.
        try:
            await self._storage.delete(object_key)
        except MediaStorageUnavailableError:
            logger.exception(f"Media {media_id} is deleted; its object {object_key!r} was left behind")

    @staticmethod
    def _result(record: Media) -> MediaRecordDTO:
        return MediaRecordDTO(
            media_id=record.media_id,
            file_name=record.file_name,
            media_type=record.media_type,
            kind=media_kind(record.media_type),
            size_bytes=record.size_bytes,
            url=MediaRecordDTO.build_url(record.media_id),
            created_at=record.created_at,
        )

    @staticmethod
    def _safe_file_name(file_name: str) -> str:
        """Reduce an uploaded name to a plain label, since it is only ever displayed."""
        stripped = file_name.strip().replace("\\", "/").rsplit("/", maxsplit=1)[-1]
        cleaned = _UNSAFE_NAME_CHARS.sub("_", stripped).strip(". ")
        return (cleaned or _FALLBACK_NAME)[:MEDIA_FILE_NAME_MAX_LENGTH]
