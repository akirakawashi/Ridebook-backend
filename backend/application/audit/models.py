"""Typed audit-log records."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.application.types.enums import AuditAction, AuditTargetType


class AuditLogEntryDTO(BaseModel):
    """One audit-log entry as returned to the dispatcher."""

    model_config = ConfigDict(frozen=True)

    audit_id: UUID
    actor: str
    action: AuditAction
    target_type: AuditTargetType
    target_id: str
    before: dict[str, object] | None
    after: dict[str, object] | None
    created_at: datetime


class AuditLogResultDTO(BaseModel):
    """One page of audit entries, newest first."""

    model_config = ConfigDict(frozen=True)

    items: tuple[AuditLogEntryDTO, ...]
    total: int
    limit: int
    offset: int
