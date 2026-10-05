"""Audit-log read service."""

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.models import AuditLogEntryDTO, AuditLogResultDTO
from backend.application.types.enums import AuditAction
from backend.infrastructure.database.repositories import AuditLogRepository


class AuditService:
    """Read dispatcher audit-log entries.

    The write path does not pass through here at all: a use case that changed something calls
    `audit.recorder.record`, which serializes the before/after snapshots once and hands them
    to `AuditLogRepository.add`. Named exactly, because a reader who goes looking for
    `AuditLogRepository.add` in the services will not find it — and would then wonder whether
    the entries they are reading came from somewhere else.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped database session."""
        self._session = session

    async def list_entries(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        target_id: str | None = None,
        action: AuditAction | None = None,
    ) -> AuditLogResultDTO:
        """Return one page of audit entries, newest first.

        ``target_id`` narrows the log to the history of one trip, route or booking — which
        is the question actually asked of an audit log. Reading the whole feed hoping to
        spot the run somebody complained about is not a workflow.
        """
        rows, total = await AuditLogRepository.list_page(
            self._session,
            limit=limit,
            offset=offset,
            target_id=target_id,
            action=action,
        )
        return AuditLogResultDTO(
            items=tuple(
                AuditLogEntryDTO(
                    audit_id=row.audit_log_id,
                    actor=row.actor,
                    action=row.action,
                    target_type=row.target_type,
                    target_id=row.target_id,
                    before=row.before,
                    after=row.after,
                    created_at=row.created_at,
                )
                for row in rows
            ),
            total=total,
            limit=limit,
            offset=offset,
        )
