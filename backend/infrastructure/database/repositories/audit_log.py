"""Persistence queries for dispatcher audit-log entries."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.application.types.enums import AuditAction, AuditTargetType
from backend.infrastructure.database.tables import AuditLog


class AuditLogRepository:
    """Append and read dispatcher audit-log entries."""

    @staticmethod
    async def add(
        session: AsyncSession,
        *,
        actor: str,
        action: AuditAction,
        target_type: AuditTargetType,
        target_id: UUID | str,
        before: dict[str, object] | None = None,
        after: dict[str, object] | None = None,
    ) -> AuditLog:
        """Append one audit entry for a dispatcher mutation."""
        entry = AuditLog(
            actor=actor,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            before=before,
            after=after,
        )
        session.add(entry)
        await session.flush()
        return entry

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        limit: int = 100,
        offset: int = 0,
        target_id: str | None = None,
        action: AuditAction | None = None,
    ) -> tuple[Sequence[AuditLog], int]:
        """Return one page of audit entries, newest first, and the total behind the filter."""
        conditions = []
        if target_id is not None:
            conditions.append(col(AuditLog.target_id) == target_id)
        if action is not None:
            conditions.append(col(AuditLog.action) == action)

        total = await session.scalar(sa_select(func.count()).select_from(AuditLog).where(*conditions)) or 0
        stmt = (
            select(AuditLog)
            .where(*conditions)
            .order_by(col(AuditLog.created_at).desc(), col(AuditLog.audit_log_id).desc())
            .limit(limit)
            .offset(offset)
        )
        return tuple((await session.execute(stmt)).scalars().all()), total
