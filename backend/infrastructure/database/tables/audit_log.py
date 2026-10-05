"""Database table for dispatcher audit-log entries."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Enum, Index, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.enums import AuditAction, AuditTargetType
from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.columns import enum_column_values
from backend.infrastructure.database.types.constants import (
    AUDIT_ACTOR_MAX_LENGTH,
    AUDIT_TARGET_ID_MAX_LENGTH,
    ENUM_MAX_LENGTH,
)


class AuditLog(BaseModel, table=True):
    """One recorded dispatcher mutation (trip create/edit/cancel/delete, booking cancel)."""

    __tablename__ = "audit_log"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        # Two readings, and the second is the reason for the first column: the whole feed,
        # newest first, and the history of one object, which is how the log is read when a
        # complaint about one trip arrives. Both carry the id as the tiebreaker the query
        # orders by, so neither has to sort what the index already returns in order.
        Index("ix_audit_log_created_id", text("created_at DESC"), text("audit_log_id DESC")),
        Index(
            "ix_audit_log_target_created",
            "target_id",
            text("created_at DESC"),
            text("audit_log_id DESC"),
        ),
    )

    audit_log_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    actor: str = Field(sa_column=Column(String(length=AUDIT_ACTOR_MAX_LENGTH), nullable=False))
    action: AuditAction = Field(
        sa_column=Column(
            Enum(AuditAction, native_enum=False, length=ENUM_MAX_LENGTH, values_callable=enum_column_values),
            nullable=False,
        ),
    )
    target_type: AuditTargetType = Field(
        sa_column=Column(
            Enum(
                AuditTargetType, native_enum=False, length=ENUM_MAX_LENGTH, values_callable=enum_column_values
            ),
            nullable=False,
        ),
    )
    target_id: str = Field(sa_column=Column(String(length=AUDIT_TARGET_ID_MAX_LENGTH), nullable=False))
    before: dict[str, object] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    after: dict[str, object] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
