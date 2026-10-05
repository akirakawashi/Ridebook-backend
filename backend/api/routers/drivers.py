"""Dispatcher endpoints for the driver registry.

Dispatcher-only in full: a driver's name, portrait and mobile reach a passenger through the
trip they are assigned to, never through a public list. The registry itself is staff data.
"""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.drivers import (
    DriverArchiveRequestDTO,
    DriverCreateRequestDTO,
    DriverUpdateRequestDTO,
)
from backend.application.drivers import (
    DriverCreateCommandDTO,
    DriverListResultDTO,
    DriverResultDTO,
    DriverService,
    DriverShowcaseListDTO,
    DriverUpdateCommandDTO,
)
from backend.application.errors import (
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    DriverNotFoundError,
    DriverPhoneTakenError,
)
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH

router = APIRouter(route_class=DishkaRoute, tags=["drivers"])

DRIVERS_DEFAULT_LIMIT = 50
DRIVERS_MAX_LIMIT = 200

_driver_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    DriverNotFoundError,
    DriverPhoneTakenError,
)


@router.get(
    "/drivers",
    response_model=DriverShowcaseListDTO,
    summary="List the team shown on the site",
)
async def list_public_drivers(service: FromDishka[DriverService]) -> DriverShowcaseListDTO:
    """Return the drivers still working here, for the About page.

    A twin of the public fleet endpoint, and deliberately narrow in the same way: no
    dispatch flags, no archive state — this is the team as a page block, not the registry.
    """
    return await service.list_showcase()


@router.get(
    "/admin/drivers",
    response_model=DriverListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_driver_errors,
    summary="List drivers (dispatcher)",
)
async def list_drivers(
    service: FromDishka[DriverService],
    query: Annotated[
        str | None,
        Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a name or phone"),
    ] = None,
    include_archived: Annotated[bool, Query(description="Include drivers who no longer work here")] = False,
    limit: Annotated[int, Query(ge=1, le=DRIVERS_MAX_LIMIT)] = DRIVERS_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DriverListResultDTO:
    """Return an alphabetical page of drivers, retired ones last."""
    return await service.list_drivers(
        query=query,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/admin/drivers",
    response_model=DriverResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_driver_errors,
    summary="Add a driver (dispatcher)",
)
async def create_driver(body: DriverCreateRequestDTO, service: FromDishka[DriverService]) -> DriverResultDTO:
    """Add one driver to the registry."""
    return await service.create(DriverCreateCommandDTO(definition=body.definition))


@router.get(
    "/admin/drivers/{driver_id}",
    response_model=DriverResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_driver_errors,
    summary="Get one driver (dispatcher)",
)
async def get_driver(driver_id: UUID, service: FromDishka[DriverService]) -> DriverResultDTO:
    """Return one registry entry."""
    return await service.get(driver_id)


@router.put(
    "/admin/drivers/{driver_id}",
    response_model=DriverResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_driver_errors,
    summary="Update a driver (dispatcher)",
)
async def update_driver(
    driver_id: UUID,
    body: DriverUpdateRequestDTO,
    service: FromDishka[DriverService],
) -> DriverResultDTO:
    """Replace a driver's content; a new number reaches every trip they run at once."""
    return await service.update(driver_id, DriverUpdateCommandDTO(definition=body.definition))


@router.post(
    "/admin/drivers/{driver_id}/archive",
    response_model=DriverResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_driver_errors,
    summary="Retire or restore a driver (dispatcher)",
)
async def archive_driver(
    driver_id: UUID,
    body: DriverArchiveRequestDTO,
    service: FromDishka[DriverService],
) -> DriverResultDTO:
    """Retire a driver instead of deleting them, so past trips keep saying who ran them."""
    return await service.set_archived(driver_id, archived=body.archived)
