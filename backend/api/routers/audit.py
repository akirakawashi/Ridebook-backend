"""Dispatcher audit-log endpoint."""

from typing import Annotated

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.application.audit import AuditLogResultDTO, AuditService
from backend.application.errors import DispatcherForbiddenError, DispatcherUnauthorizedError
from backend.application.types.enums import AuditAction

router = APIRouter(route_class=DishkaRoute, tags=["audit"])

_audit_errors = build_error_responses(DispatcherUnauthorizedError, DispatcherForbiddenError)

AUDIT_DEFAULT_LIMIT = 50
AUDIT_MAX_LIMIT = 200


@router.get(
    "/admin/audit",
    response_model=AuditLogResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_audit_errors,
    summary="List dispatcher audit log",
)
async def list_audit(
    service: FromDishka[AuditService],
    limit: Annotated[
        int, Query(ge=1, le=AUDIT_MAX_LIMIT, description="Maximum entries")
    ] = AUDIT_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Number of entries to skip")] = 0,
    target: Annotated[
        str | None,
        Query(description="Narrow the log to one trip, route, booking or content key"),
    ] = None,
    action: Annotated[AuditAction | None, Query(description="Keep only entries of this action")] = None,
) -> AuditLogResultDTO:
    """Return one page of dispatcher audit-log entries, newest first."""
    return await service.list_entries(limit=limit, offset=offset, target_id=target, action=action)
