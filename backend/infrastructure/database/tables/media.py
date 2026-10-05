"""Database table for uploaded photos and documents."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, Index, String, Uuid, text
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import (
    MEDIA_FILE_NAME_MAX_LENGTH,
    MEDIA_OBJECT_KEY_MAX_LENGTH,
    MEDIA_TYPE_MAX_LENGTH,
)
from backend.infrastructure.database.base import BaseModel


class Media(BaseModel, table=True):
    """Metadata for one object held in S3-compatible storage.

    The bytes live in the bucket; this row is what makes them listable, addressable by a
    stable id, and deletable. ``object_key`` is server-generated — the uploaded file name is
    kept only as a label, so a crafted name can never influence where the object is written.
    """

    __tablename__ = "media"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="ck_media_size_positive"),
        Index("ix_media_created_id", text("created_at DESC"), "media_id"),
    )

    media_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    object_key: str = Field(
        sa_column=Column(String(length=MEDIA_OBJECT_KEY_MAX_LENGTH), unique=True, nullable=False),
    )
    file_name: str = Field(sa_column=Column(String(length=MEDIA_FILE_NAME_MAX_LENGTH), nullable=False))
    media_type: str = Field(sa_column=Column(String(length=MEDIA_TYPE_MAX_LENGTH), nullable=False))
    size_bytes: int = Field(sa_column=Column(BigInteger(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
