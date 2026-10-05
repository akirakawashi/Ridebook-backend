"""Dispatcher endpoints for filling and correcting the city and stop dictionary."""

from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Query

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.application.dictionary import (
    CityListResultDTO,
    CityRecordDTO,
    CityStopsResultDTO,
    DictionaryNameCommandDTO,
    DictionaryService,
    StopRecordDTO,
)
from backend.application.errors import (
    CityNotFoundError,
    DictionaryEntryExistsError,
    DictionaryEntryInUseError,
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    StopNotFoundError,
)
from backend.application.trips import TripCitySuggestionListDTO, TripService, TripStopSuggestionListDTO
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH

router = APIRouter(route_class=DishkaRoute, tags=["dictionary"])

CITIES_DEFAULT_LIMIT = 50
CITIES_MAX_LIMIT = 200

_dictionary_errors = build_error_responses(
    DispatcherUnauthorizedError,
    DispatcherForbiddenError,
    CityNotFoundError,
    StopNotFoundError,
    DictionaryEntryExistsError,
    DictionaryEntryInUseError,
)


@router.get(
    "/admin/dictionary/cities",
    response_model=CityListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="List dictionary cities (dispatcher)",
)
async def list_cities(
    service: FromDishka[DictionaryService],
    query: Annotated[
        str | None, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a city name")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=CITIES_MAX_LIMIT)] = CITIES_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CityListResultDTO:
    """Return an alphabetical page of cities with their stop counts."""
    return await service.list_cities(query=query, limit=limit, offset=offset)


@router.post(
    "/admin/dictionary/cities",
    response_model=CityRecordDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Add a city (dispatcher)",
)
async def add_city(body: DictionaryNameCommandDTO, service: FromDishka[DictionaryService]) -> CityRecordDTO:
    """Add one city to the dictionary."""
    return await service.add_city(name=body.name)


@router.patch(
    "/admin/dictionary/cities/{city_id}",
    response_model=CityRecordDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Rename a city (dispatcher)",
)
async def rename_city(
    city_id: UUID,
    body: DictionaryNameCommandDTO,
    service: FromDishka[DictionaryService],
) -> CityRecordDTO:
    """Rename one city.

    A correction, not a move: trips and routes hold the city by id, so every one of them —
    and what passengers search by — follows the new spelling at once, and the labels they
    display are rebuilt behind it. Reusing an entry to mean a different place is what
    creating a new one is for.
    """
    return await service.rename_city(city_id, name=body.name)


@router.delete(
    "/admin/dictionary/cities/{city_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Delete an unused city (dispatcher)",
)
async def delete_city(city_id: UUID, service: FromDishka[DictionaryService]) -> None:
    """Remove a city no trip and no route stands on, together with its stops."""
    await service.delete_city(city_id)


@router.get(
    "/admin/dictionary/cities/{city_id}/stops",
    response_model=CityStopsResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="List the stops of one city (dispatcher)",
)
async def list_city_stops(city_id: UUID, service: FromDishka[DictionaryService]) -> CityStopsResultDTO:
    """Return every stop that belongs to one city."""
    return await service.list_stops(city_id)


@router.post(
    "/admin/dictionary/cities/{city_id}/stops",
    response_model=StopRecordDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Add a stop to a city (dispatcher)",
)
async def add_city_stop(
    city_id: UUID,
    body: DictionaryNameCommandDTO,
    service: FromDishka[DictionaryService],
) -> StopRecordDTO:
    """Add one stop to a city; a stop only exists inside its city."""
    return await service.add_stop(city_id, name=body.name)


@router.patch(
    "/admin/dictionary/cities/{city_id}/stops/{stop_id}",
    response_model=StopRecordDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Rename a stop (dispatcher)",
)
async def rename_city_stop(
    city_id: UUID,
    stop_id: UUID,
    body: DictionaryNameCommandDTO,
    service: FromDishka[DictionaryService],
) -> StopRecordDTO:
    """Rename one stop inside its city, rebuilding every label that quotes it."""
    return await service.rename_stop(city_id, stop_id, name=body.name)


@router.delete(
    "/admin/dictionary/cities/{city_id}/stops/{stop_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Delete an unused stop (dispatcher)",
)
async def delete_city_stop(city_id: UUID, stop_id: UUID, service: FromDishka[DictionaryService]) -> None:
    """Remove a stop no trip and no route stands on."""
    await service.delete_stop(city_id, stop_id)


@router.get(
    "/admin/dictionary/cities/suggest",
    response_model=TripCitySuggestionListDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Suggest city names from the whole dictionary (dispatcher)",
)
async def suggest_dictionary_cities(
    service: FromDishka[TripService],
    query: Annotated[
        str,
        Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a city or stop name"),
    ],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> TripCitySuggestionListDTO:
    """Suggest cities the dispatcher may build a route through, trips or no trips.

    The passenger-facing twin under `/trips` only offers cities that currently carry a
    bookable trip; here the whole dictionary is fair game, because a route is normally
    described before the first trip on it exists.
    """
    return await service.list_city_suggestions(query=query, limit=limit, bookable_only=False)


@router.get(
    "/admin/dictionary/stops/suggest",
    response_model=TripStopSuggestionListDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_dictionary_errors,
    summary="Suggest stop names inside a city from the whole dictionary (dispatcher)",
)
async def suggest_dictionary_stops(
    service: FromDishka[TripService],
    city: Annotated[
        str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="City the stop belongs to")
    ],
    query: Annotated[
        str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH, description="Part of a stop name")
    ],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> TripStopSuggestionListDTO:
    """Suggest boarding points inside one city, whether or not any trip serves them yet."""
    return await service.list_stop_suggestions(city=city, query=query, limit=limit, bookable_only=False)
