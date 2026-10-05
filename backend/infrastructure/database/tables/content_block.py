"""Database table for editable site content."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import CONTENT_KEY_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel


class ContentBlock(BaseModel, table=True):
    """One editable chunk of site content, addressed by a stable key.

    The body is stored as JSONB rather than as columns because its shape belongs to the
    page, not to the database: adding a field to a driver card must not cost a migration.
    Validation lives in the application layer, which parses the body into typed models on
    read and refuses to store anything that does not match on write.

    Today a single key holds the whole document. Keys exist so a second, independently
    edited chunk can be added later without touching the schema.
    """

    __tablename__ = "content_block"  # pyrefly: ignore[bad-override]
    __table_args__ = (CheckConstraint("version > 0", name="ck_content_blocks_version_positive"),)

    content_block_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    block_key: str = Field(
        sa_column=Column(String(length=CONTENT_KEY_MAX_LENGTH), unique=True, nullable=False),
    )
    body: dict[str, object] = Field(sa_column=Column(JSONB, nullable=False))
    version: int = Field(default=1, sa_column=Column(Integer(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        ),
    )
