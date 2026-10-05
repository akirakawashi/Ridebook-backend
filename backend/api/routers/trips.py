"""Trip endpoints: public passenger listing and dispatcher administration."""

from datetime import date, datetime
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.trips import TripCreateRequestDTO, TripUpdateRequestDTO
from backend.application.errors import (
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    TripCannotCancelError,
    TripCannotUpdateError,
    TripHasBookingsError,
    TripNotFoundError,
    TripValidationError,
    TripVersionConflictError,
)
from backend.application.trips import (
    AdminTripListResultDTO,
    TripCitySuggestionListDTO,
    TripCreateCommandDTO,
    TripListResultDTO,
    TripPublicDTO,
    TripResultDTO,
    TripService,
    TripStopSuggestionListDTO,
    TripUpdateCommandDTO,
)
from backend.application.trips.pagination import CURSOR_MAX_LENGTH
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH
from backend.application.types.enums import AdminTripStatusFilter, TripListSort

router = APIRouter(route_class=DishkaRoute, tags=["trips"])

FEED_DEFAULT_LIMIT = 20
FEED_MAX_LIMIT = 50
ADMIN_TRIPS_DEFAULT_LIMIT = 25
ADMIN_TRIPS_MAX_LIMIT = 100

_admin_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    TripNotFoundError,
    TripVersionConflictError,
    TripValidationError,
    TripHasBookingsError,
    TripCannotCancelError,
    TripCannotUpdateError,
)


@router.get(
    "/trips",
    response_model=TripListResultDTO,
    responses=build_error_responses(TripValidationError),
    summary="List available trips",
)
async def list_trips(  # noqa: PLR0917 — public feed exposes independent cursor filters explicitly
    service: FromDishka[TripService],
    origin: Annotated[
        str | None,
        Query(max_length=SEARCH_QUERY_MAX_LENGTH, description="Filter by start point"),
    ] = None,
    destination: Annotated[
        str | None,
        Query(max_length=SEARCH_QUERY_MAX_LENGTH, description="Filter by end point"),
    ] = None,
    travel_date: Annotated[
        date | None,
        Query(alias="date", description="Local departure date at the selected boarding stop"),
    ] = None,
    sort: TripListSort = TripListSort.TIME,
    limit: Annotated[
        int, Query(ge=1, le=FEED_MAX_LIMIT, description="Maximum trips to return")
    ] = FEED_DEFAULT_LIMIT,
    cursor: Annotated[
        str | None, Query(max_length=CURSOR_MAX_LENGTH, description="Opaque cursor from next_cursor")
    ] = None,
) -> TripListResultDTO:
    """Return available trips (SCHEDULED, not yet departed, with free seats)."""
    return await service.list_available(
        origin=origin,
        destination=destination,
        travel_date=travel_date,
        sort=sort,
        limit=limit,
        cursor=cursor,
    )


@router.get(
    "/trips/stops/suggest",
    response_model=TripStopSuggestionListDTO,
    summary="Suggest stop names",
)
async def list_trip_stop_suggestions(
    service: FromDishka[TripService],
    city: Annotated[
        str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="City the stop belongs to")
    ],
    query: Annotated[
        str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a stop name")
    ],
    limit: Annotated[int, Query(ge=1, le=20, description="Maximum suggestions to return")] = 8,
) -> TripStopSuggestionListDTO:
    """Return stop-name suggestions from inside one city for realtime autocomplete."""
    return await service.list_stop_suggestions(city=city, query=query, limit=limit)


@router.get(
    "/trips/cities/suggest",
    response_model=TripCitySuggestionListDTO,
    summary="Suggest city names",
)
async def list_trip_city_suggestions(
    service: FromDishka[TripService],
    query: Annotated[
        str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a city name")
    ],
    limit: Annotated[int, Query(ge=1, le=20, description="Maximum suggestions to return")] = 8,
) -> TripCitySuggestionListDTO:
    """Return distinct city-name suggestions for realtime autocomplete."""
    return await service.list_city_suggestions(query=query, limit=limit)


@router.get(
    "/trips/{trip_id}",
    response_model=TripPublicDTO,
    summary="Get one available trip",
    responses=build_error_responses(TripNotFoundError),
)
async def get_trip(
    trip_id: UUID,
    service: FromDishka[TripService],
    from_stop_id: Annotated[UUID | None, Query(description="Boarding stop id")] = None,
    to_stop_id: Annotated[UUID | None, Query(description="Alighting stop id")] = None,
) -> TripPublicDTO:
    """Return one available trip for a passenger."""
    return await service.get_available(
        trip_id,
        from_stop_id=from_stop_id,
        to_stop_id=to_stop_id,
    )


@router.get(
    "/admin/trips",
    response_model=AdminTripListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="List all trips (dispatcher)",
)
async def list_all_trips(  # noqa: PLR0917 — FastAPI exposes independent query filters explicitly
    service: FromDishka[TripService],
    limit: Annotated[int, Query(ge=1, le=ADMIN_TRIPS_MAX_LIMIT)] = ADMIN_TRIPS_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    query: Annotated[str | None, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH)] = None,
    status: AdminTripStatusFilter = AdminTripStatusFilter.ALL,
    departure_from: Annotated[
        datetime | None, Query(description="First stop departs at or after this moment")
    ] = None,
    departure_to: Annotated[
        datetime | None,
        Query(description="First stop departs strictly before this moment, so a day is [00:00, 00:00)"),
    ] = None,
    route_id: Annotated[UUID | None, Query(description="Only trips generated from this route")] = None,
    vehicle_id: Annotated[UUID | None, Query(description="Only trips run by this vehicle")] = None,
    driver_id: Annotated[UUID | None, Query(description="Only trips run by this driver")] = None,
) -> AdminTripListResultDTO:
    """Return a filtered, paginated trip list with seat statistics."""
    return await service.list_all(
        limit=limit,
        offset=offset,
        query=query,
        status=status,
        departure_from=departure_from,
        departure_to=departure_to,
        route_id=route_id,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
    )


@router.get(
    "/admin/trips/{trip_id}",
    response_model=TripResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Get one trip (dispatcher)",
)
async def get_admin_trip(trip_id: UUID, service: FromDishka[TripService]) -> TripResultDTO:
    """Return one trip with seat statistics for the dispatcher."""
    return await service.get(trip_id)


@router.post(
    "/admin/trips",
    response_model=TripResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Create a trip (dispatcher)",
)
async def create_trip(body: TripCreateRequestDTO, service: FromDishka[TripService]) -> TripResultDTO:
    """Create one trip."""
    return await service.create(TripCreateCommandDTO(definition=body.definition, route_id=body.route_id))


@router.put(
    "/admin/trips/{trip_id}",
    response_model=TripResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Update a trip (dispatcher)",
)
async def update_trip(
    trip_id: UUID, body: TripUpdateRequestDTO, service: FromDishka[TripService]
) -> TripResultDTO:
    """Replace a trip's content under optimistic concurrency."""
    return await service.update(
        trip_id,
        TripUpdateCommandDTO(expected_version=body.expected_version, definition=body.definition),
    )


@router.post(
    "/admin/trips/{trip_id}/cancel",
    response_model=TripResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Cancel a trip (dispatcher)",
)
async def cancel_trip(trip_id: UUID, service: FromDishka[TripService]) -> TripResultDTO:
    """Cancel a trip and release its bookings."""
    return await service.cancel(trip_id)


@router.delete(
    "/admin/trips/{trip_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_admin_errors,
    summary="Delete a trip (dispatcher)",
)
async def delete_trip(trip_id: UUID, service: FromDishka[TripService]) -> None:
    """Delete a trip."""
    await service.delete(trip_id)
