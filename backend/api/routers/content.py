"""Editable site-content endpoints: public read and dispatcher replacement."""

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.content import SiteContentUpdateRequestDTO
from backend.application.content import ContentService, SiteContentResultDTO, SiteContentUpdateCommandDTO
from backend.application.errors import (
    ContentVersionConflictError,
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
)

router = APIRouter(route_class=DishkaRoute, tags=["content"])

_admin_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    ContentVersionConflictError,
)


@router.get(
    "/content",
    response_model=SiteContentResultDTO,
    summary="Get editable site content",
)
async def get_content(service: FromDishka[ContentService]) -> SiteContentResultDTO:
    """Return the saved site content, or an empty result when nothing is saved yet."""
    return await service.get()


@router.put(
    "/admin/content",
    response_model=SiteContentResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Replace site content (dispatcher)",
)
async def replace_content(
    body: SiteContentUpdateRequestDTO,
    service: FromDishka[ContentService],
) -> SiteContentResultDTO:
    """Replace the whole site content under optimistic concurrency."""
    return await service.replace(
        SiteContentUpdateCommandDTO(expected_version=body.expected_version, content=body.content),
    )
