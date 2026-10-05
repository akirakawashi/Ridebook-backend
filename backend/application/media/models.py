"""Typed contracts for uploaded media."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.application.types.constants import MEDIA_URL_PREFIX


class MediaKind(StrEnum):
    """What a stored object is used for, so the picker can offer the right files."""

    IMAGE = "image"
    DOCUMENT = "document"


class MediaModel(BaseModel):
    """Strict immutable base for media contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class MediaRecordDTO(MediaModel):
    """One stored object as shown to the dispatcher.

    ``url`` is what goes into site content. It is served by the API rather than by the
    storage endpoint directly, so the bucket stays private and no extra port is published.
    """

    media_id: UUID
    file_name: str
    media_type: str
    kind: MediaKind
    size_bytes: int
    url: str
    created_at: datetime

    @staticmethod
    def build_url(media_id: UUID) -> str:
        """Return the stable public path of one stored object."""
        return f"{MEDIA_URL_PREFIX}/{media_id}"


class MediaListResultDTO(MediaModel):
    """Everything currently stored, newest first."""

    items: tuple[MediaRecordDTO, ...]


class MediaContentDTO(MediaModel):
    """One stored object's bytes, the type it is served as, and the name it is saved under."""

    data: bytes
    media_type: str
    file_name: str
