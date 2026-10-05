"""Dispatcher endpoints for the vehicle registry."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.vehicles import (
    VehicleArchiveRequestDTO,
    VehicleCreateRequestDTO,
    VehicleUpdateRequestDTO,
)
from backend.application.errors import (
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    VehicleNotFoundError,
    VehiclePlateTakenError,
)
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH
from backend.application.vehicles import (
    VehicleCreateCommandDTO,
    VehicleListResultDTO,
    VehicleResultDTO,
    VehicleService,
    VehicleShowcaseListDTO,
    VehicleUpdateCommandDTO,
)

router = APIRouter(route_class=DishkaRoute, tags=["vehicles"])

VEHICLES_DEFAULT_LIMIT = 50
VEHICLES_MAX_LIMIT = 200

_vehicle_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    VehicleNotFoundError,
    VehiclePlateTakenError,
)


@router.get(
    "/vehicles",
    response_model=VehicleShowcaseListDTO,
    summary="List the fleet shown on the site",
)
async def list_public_vehicles(service: FromDishka[VehicleService]) -> VehicleShowcaseListDTO:
    """Return the vehicles a carrier chose to show, for the About page.

    Public on purpose and deliberately narrow: no plate, no dispatch flags — this is the
    fleet as a marketing block, not the registry.
    """
    return await service.list_showcase()


@router.get(
    "/admin/vehicles",
    response_model=VehicleListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_vehicle_errors,
    summary="List vehicles (dispatcher)",
)
async def list_vehicles(
    service: FromDishka[VehicleService],
    query: Annotated[
        str | None,
        Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a name or plate"),
    ] = None,
    include_archived: Annotated[bool, Query(description="Include retired vehicles")] = False,
    limit: Annotated[int, Query(ge=1, le=VEHICLES_MAX_LIMIT)] = VEHICLES_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VehicleListResultDTO:
    """Return an alphabetical page of vehicles, retired ones last."""
    return await service.list_vehicles(
        query=query,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/admin/vehicles",
    response_model=VehicleResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_vehicle_errors,
    summary="Add a vehicle (dispatcher)",
)
async def create_vehicle(
    body: VehicleCreateRequestDTO, service: FromDishka[VehicleService]
) -> VehicleResultDTO:
    """Add one vehicle to the registry."""
    return await service.create(VehicleCreateCommandDTO(definition=body.definition))


@router.get(
    "/admin/vehicles/{vehicle_id}",
    response_model=VehicleResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_vehicle_errors,
    summary="Get one vehicle (dispatcher)",
)
async def get_vehicle(vehicle_id: UUID, service: FromDishka[VehicleService]) -> VehicleResultDTO:
    """Return one registry entry."""
    return await service.get(vehicle_id)


@router.put(
    "/admin/vehicles/{vehicle_id}",
    response_model=VehicleResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_vehicle_errors,
    summary="Update a vehicle (dispatcher)",
)
async def update_vehicle(
    vehicle_id: UUID,
    body: VehicleUpdateRequestDTO,
    service: FromDishka[VehicleService],
) -> VehicleResultDTO:
    """Replace a vehicle's content; trips keep the capacity they were created with."""
    return await service.update(vehicle_id, VehicleUpdateCommandDTO(definition=body.definition))


@router.post(
    "/admin/vehicles/{vehicle_id}/archive",
    response_model=VehicleResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_vehicle_errors,
    summary="Retire or restore a vehicle (dispatcher)",
)
async def archive_vehicle(
    vehicle_id: UUID,
    body: VehicleArchiveRequestDTO,
    service: FromDishka[VehicleService],
) -> VehicleResultDTO:
    """Retire a vehicle instead of deleting it, so past trips keep saying which bus ran them."""
    return await service.set_archived(vehicle_id, archived=body.archived)
