"""The write side of the audit log.

Every service that changes something records it the same way: a typed snapshot before, a
typed snapshot after, dumped to JSON. That was five copies of one function, so it lives
here once — and the snapshots stay typed models right up to the moment they become JSONB.
"""

from collections.abc import Mapping
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.types.enums import AuditAction, AuditTargetType
from backend.infrastructure.database.repositories import AuditLogRepository

#: Who the log records. Dispatchers share one password, so there is nobody more specific to
#: name; the column exists so that naming them individually later costs no migration.
DISPATCHER_ACTOR = "dispatcher"

#: A passenger acting on their own booking. Named apart from the dispatcher because the first
#: question asked of a cancelled booking months later is who cancelled it.
CUSTOMER_ACTOR = "customer"

#: A snapshot is normally one of the domain's own models. Site content is the exception:
#: it is stored as a JSON document whose older versions may no longer fit today's schema,
#: and re-parsing it just to record it would quietly drop exactly the history worth keeping.
AuditSnapshot = BaseModel | Mapping[str, object]


def _as_json(snapshot: AuditSnapshot | None) -> dict[str, object] | None:
    if snapshot is None:
        return None
    return snapshot.model_dump(mode="json") if isinstance(snapshot, BaseModel) else dict(snapshot)


async def record(
    session: AsyncSession,
    *,
    action: AuditAction,
    target_type: AuditTargetType,
    target_id: UUID | str,
    actor: str = DISPATCHER_ACTOR,
    before: AuditSnapshot | None = None,
    after: AuditSnapshot | None = None,
) -> None:
    """Append one audit entry describing a change worth explaining later.

    ``before`` and ``after`` are the domain's own snapshot models — a creation has no
    before, a deletion has no after — and are serialized here rather than by every caller.
    ``actor`` defaults to the dispatcher because that is who almost every entry is about.
    """
    await AuditLogRepository.add(
        session,
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        before=_as_json(before),
        after=_as_json(after),
    )
