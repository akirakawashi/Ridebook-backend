"""Dispatcher endpoints for route templates and the trips generated from them."""

from datetime import date
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.routes import (
    RouteArchiveRequestDTO,
    RouteCreateRequestDTO,
    RouteDuplicateRequestDTO,
    RouteTripsGenerateRequestDTO,
    RouteUpdateRequestDTO,
)
from backend.application.errors import (
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    RouteHasNoStopsError,
    RouteHasTripsError,
    RouteNameTakenError,
    RouteNotFoundError,
    TripValidationError,
)
from backend.application.routes import (
    RouteCreateCommandDTO,
    RouteDuplicateCommandDTO,
    RouteListResultDTO,
    RouteResultDTO,
    RouteResyncPlanDTO,
    RouteResyncResultDTO,
    RouteService,
    RouteTripDateListDTO,
    RouteTripsGenerateCommandDTO,
    RouteTripsGenerateResultDTO,
    RouteUpdateCommandDTO,
)
from backend.application.trips import TripDraftDTO
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH

router = APIRouter(route_class=DishkaRoute, tags=["routes"])

ROUTES_DEFAULT_LIMIT = 50
ROUTES_MAX_LIMIT = 200

_route_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    RouteNotFoundError,
    RouteNameTakenError,
    RouteHasNoStopsError,
    RouteHasTripsError,
    TripValidationError,
)


@router.get(
    "/admin/routes",
    response_model=RouteListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="List route templates (dispatcher)",
)
async def list_routes(
    service: FromDishka[RouteService],
    query: Annotated[
        str | None,
        Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a route name"),
    ] = None,
    include_archived: Annotated[bool, Query(description="Include retired routes")] = False,
    limit: Annotated[int, Query(ge=1, le=ROUTES_MAX_LIMIT)] = ROUTES_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RouteListResultDTO:
    """Return an alphabetical page of route templates."""
    return await service.list_routes(
        query=query,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/admin/routes",
    response_model=RouteResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Create a route template (dispatcher)",
)
async def create_route(body: RouteCreateRequestDTO, service: FromDishka[RouteService]) -> RouteResultDTO:
    """Create one route template."""
    return await service.create(RouteCreateCommandDTO(definition=body.definition))


@router.get(
    "/admin/routes/{route_id}",
    response_model=RouteResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Get one route template (dispatcher)",
)
async def get_route(route_id: UUID, service: FromDishka[RouteService]) -> RouteResultDTO:
    """Return one route template with all its stops and prices."""
    return await service.get(route_id)


@router.put(
    "/admin/routes/{route_id}",
    response_model=RouteResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Update a route template (dispatcher)",
)
async def update_route(
    route_id: UUID,
    body: RouteUpdateRequestDTO,
    service: FromDishka[RouteService],
) -> RouteResultDTO:
    """Replace a route's content; trips already generated from it are untouched."""
    return await service.update(route_id, RouteUpdateCommandDTO(definition=body.definition))


@router.post(
    "/admin/routes/{route_id}/duplicate",
    response_model=RouteResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Copy a route, optionally reversed (dispatcher)",
)
async def duplicate_route(
    route_id: UUID,
    body: RouteDuplicateRequestDTO,
    service: FromDishka[RouteService],
) -> RouteResultDTO:
    """Copy one route under a new name.

    With `reverse`, the copy walks the same points backwards and mirrors the fare matrix —
    the return leg priced identically without re-typing every pair. Times are carried over
    unchanged and are meant to be edited: only the dispatcher knows when the way back runs.
    """
    return await service.duplicate(route_id, RouteDuplicateCommandDTO(name=body.name, reverse=body.reverse))


@router.post(
    "/admin/routes/{route_id}/archive",
    response_model=RouteResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Retire or restore a route (dispatcher)",
)
async def archive_route(
    route_id: UUID,
    body: RouteArchiveRequestDTO,
    service: FromDishka[RouteService],
) -> RouteResultDTO:
    """Retire a seasonal route instead of deleting it, so its trips keep pointing at it."""
    return await service.set_archived(route_id, archived=body.archived)


@router.delete(
    "/admin/routes/{route_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Delete a route template (dispatcher)",
)
async def delete_route(route_id: UUID, service: FromDishka[RouteService]) -> None:
    """Delete a route that never produced a trip; otherwise archive it instead."""
    await service.delete(route_id)


@router.get(
    "/admin/routes/{route_id}/draft",
    response_model=TripDraftDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Build a trip definition from a route (dispatcher)",
)
async def build_route_draft(
    route_id: UUID,
    service: FromDishka[RouteService],
    travel_date: Annotated[
        date,
        Query(alias="date", description="Local date the first stop departs on"),
    ],
    skip: Annotated[
        list[int] | None,
        Query(description="Route stop positions this run does not serve"),
    ] = None,
) -> TripDraftDTO:
    """Return a ready-to-edit trip definition for one date.

    Nothing is created: the dispatcher reviews and edits the result, then posts it to the
    ordinary trip-creation endpoint.
    """
    return await service.build_trip_definition(
        route_id,
        travel_date=travel_date,
        skipped_positions=skip or (),
    )


@router.post(
    "/admin/routes/{route_id}/trips",
    response_model=RouteTripsGenerateResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Generate trips from a route for many dates (dispatcher)",
)
async def generate_route_trips(
    route_id: UUID,
    body: RouteTripsGenerateRequestDTO,
    service: FromDishka[RouteService],
) -> RouteTripsGenerateResultDTO:
    """Create one trip per requested date and report what every date produced.

    Dates that already carry a live trip from this route, or whose departure has passed,
    are reported under `skipped` instead of failing the whole batch.
    """
    return await service.generate_trips(
        route_id,
        RouteTripsGenerateCommandDTO(
            dates=tuple(body.dates),
            skipped_positions=tuple(body.skipped_positions),
            total_seats=body.total_seats,
            vehicle_id=body.vehicle_id,
            # An omitted field means "whatever the route runs with"; an explicit null means
            # "this batch runs without one", and the two must not collapse into each other.
            inherit_vehicle="vehicle_id" not in body.model_fields_set,
            driver_id=body.driver_id,
            inherit_driver="driver_id" not in body.model_fields_set,
        ),
    )


@router.get(
    "/admin/routes/{route_id}/trips/resync",
    response_model=RouteResyncPlanDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Preview re-applying a route to its future trips (dispatcher)",
)
async def plan_route_resync(route_id: UUID, service: FromDishka[RouteService]) -> RouteResyncPlanDTO:
    """Report which future trips a route edit could be pushed into, and which it cannot."""
    return await service.plan_resync(route_id)


@router.post(
    "/admin/routes/{route_id}/trips/resync",
    response_model=RouteResyncResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="Re-apply a route to its future trips (dispatcher)",
)
async def resync_route_trips(route_id: UUID, service: FromDishka[RouteService]) -> RouteResyncResultDTO:
    """Push the route's current content into future trips nobody has booked.

    Each trip keeps its own date and the stops it was generated to serve; trips with
    booking history, and trips whose stops were edited by hand, are reported untouched.
    """
    return await service.resync_trips(route_id)


@router.get(
    "/admin/routes/{route_id}/trips/dates",
    response_model=RouteTripDateListDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_route_errors,
    summary="List dates a route already has trips on (dispatcher)",
)
async def list_route_trip_dates(
    route_id: UUID,
    service: FromDishka[RouteService],
    date_from: Annotated[date, Query(alias="from", description="First local date of the window")],
    date_to: Annotated[date, Query(alias="to", description="Last local date of the window, inclusive")],
) -> RouteTripDateListDTO:
    """Return the trips this route already produced inside a date window, cancelled ones included."""
    return await service.list_trip_dates(route_id, date_from=date_from, date_to=date_to)
