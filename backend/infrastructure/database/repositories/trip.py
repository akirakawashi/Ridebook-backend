"""Persistence queries for multi-stop trips and their price matrix."""

from collections.abc import Container, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from itertools import pairwise
from typing import Any, cast
from uuid import UUID

from sqlalchemy import and_, case, delete, func, or_, true
from sqlalchemy import select as sa_select
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.expression import CTE
from sqlmodel import col, select

from backend.application.types.enums import AdminTripStatusFilter, TripListSort, TripStatus
from backend.application.types.naming import normalize_name
from backend.infrastructure.database.repositories.locks import AdvisoryLock, advisory_xact_lock
from backend.infrastructure.database.repositories.predicates import active_booking_condition
from backend.infrastructure.database.repositories.rows import get_row
from backend.infrastructure.database.tables import (
    Booking,
    City,
    Driver,
    Route,
    Trip,
    TripPrice,
    TripSegment,
    TripStop,
    Vehicle,
)
from backend.infrastructure.database.types.search import contains_pattern


@dataclass(frozen=True, slots=True)
class OverlappingTripDTO:
    """One live trip already standing in the way of the bus or the driver being assigned."""

    trip_id: UUID
    vehicle_id: UUID | None
    driver_id: UUID | None
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True, slots=True)
class NewTripStopDTO:
    """Persistence payload for one ordered stop."""

    position: int
    name: str
    city_id: UUID
    stop_id: UUID
    arrival_at: datetime | None
    departure_at: datetime | None
    pickup_allowed: bool
    dropoff_allowed: bool


@dataclass(frozen=True, slots=True)
class NewTripPriceDTO:
    """Persistence payload for one full-matrix OD price."""

    from_position: int
    to_position: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class JoinedVehicleDTO:
    """The vehicle columns a listing query joins in.

    One value instead of three loose fields, and it satisfies `VehicleIdentity`, so the
    application maps it exactly like a registry row.
    """

    vehicle_id: UUID
    name: str
    plate: str


@dataclass(frozen=True, slots=True)
class JoinedDriverDTO:
    """The driver columns a dispatcher listing joins in.

    A twin of `JoinedVehicleDTO`, and for the same reason: the listing rebuilds the person
    from joined columns rather than loading the registry row, so one value keeps three
    fields from travelling loose.
    """

    driver_id: UUID
    last_name: str
    first_name: str
    middle_name: str
    phone: str


@dataclass(frozen=True, slots=True)
class PublicTripCandidateDTO:
    """One lean, already filtered public offer returned directly by SQL."""

    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    free_seats: int
    intermediate_stops: int
    vehicle: JoinedVehicleDTO


@dataclass(frozen=True, slots=True)
class AdminTripPageCandidateDTO:
    """One dispatcher list row before segment occupancy is attached."""

    trip_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    total_seats: int
    status: TripStatus
    route_id: UUID | None
    route_name: str | None
    vehicle: JoinedVehicleDTO
    driver: JoinedDriverDTO


@dataclass(frozen=True, slots=True)
class RouteTripDateRowDTO:
    """One trip already generated from a route, keyed by when it leaves its first stop."""

    trip_id: UUID
    departure_at: datetime
    status: TripStatus


@dataclass(frozen=True, slots=True)
class AdminTripSegmentCandidateDTO:
    """One adjacent segment load for a trip selected into the admin page."""

    trip_id: UUID
    trip_segment_id: UUID
    position: int
    origin: str
    destination: str
    booked_seats: int


def _joined_vehicle(row: Row[Any]) -> JoinedVehicleDTO:
    """Rebuild the vehicle this run is driven by, out of the columns the listing joined in."""
    return JoinedVehicleDTO(vehicle_id=row.vehicle_id, name=row.vehicle_name, plate=row.vehicle_plate)


def _joined_driver(row: Row[Any]) -> JoinedDriverDTO:
    """Rebuild the driver of this run, out of the columns the listing joined in."""
    return JoinedDriverDTO(
        driver_id=row.driver_id,
        last_name=row.driver_last_name,
        first_name=row.driver_first_name,
        middle_name=row.driver_middle_name,
        phone=row.driver_phone,
    )


def _boardable_at(
    stop: type[TripStop],
    *,
    boardable_after: datetime,
    departure_from: datetime | None,
    departure_to: datetime | None,
) -> list[ColumnElement[bool]]:
    """Everything that has to be true of the stop a passenger is sold a seat from.

    Written once and asked twice: of the stop the query settles on, and — for a named city —
    of the candidates the «which stop of this city» subquery chooses between. A condition
    left out of the subquery is the whole bug this exists to prevent: the subquery picks the
    earliest stop of the city, the outer query then demands something that stop cannot give,
    and the conjunction holds for no row at all, so the trip leaves the results entirely
    instead of being offered from the next stop of the same city that qualifies.
    """
    conditions = [
        col(stop.pickup_allowed).is_(True),
        col(stop.departure_at).is_not(None),
        # Not «has not left yet»: selling closes before boarding, and the caller says when.
        # Three spellings of that used to disagree the moment the cutoff stopped being zero.
        col(stop.departure_at) > boardable_after,
    ]
    if departure_from is not None:
        conditions.append(col(stop.departure_at) >= departure_from)
    if departure_to is not None:
        conditions.append(col(stop.departure_at) < departure_to)
    return conditions


def _city_name_matches(query: str) -> ColumnElement[bool]:
    """Match a typed city name against the dictionary the same way suggestions do.

    Same normalization as the autocomplete, so a city the passenger picked from the
    menu always matches the trips behind it, «ё» and capitals included.
    """
    contains = contains_pattern(normalize_name(query))
    return col(City.name_key).like(contains, escape="\\")


def _admin_trip_search_conditions(query: str | None) -> list[ColumnElement[bool]]:
    """Build exact UUID and trigram-friendly stop-name search predicates."""
    conditions: list[ColumnElement[bool]] = []
    if not query:
        return conditions
    for token in query.strip().split():
        pattern = contains_pattern(token)
        matching_stop = col(Trip.trip_id).in_(
            select(col(TripStop.trip_id)).where(col(TripStop.name).ilike(pattern, escape="\\")),
        )
        try:
            trip_id = UUID(token)
        except ValueError:
            conditions.append(matching_stop)
        else:
            conditions.append(col(Trip.trip_id) == trip_id)
    return conditions


#: Filters that only a live run can satisfy: they ask about seats or about departure, and a
#: cancelled trip has neither to offer.
_SCHEDULED_ONLY_FILTERS = frozenset(
    {
        AdminTripStatusFilter.SCHEDULED,
        AdminTripStatusFilter.ACTIVE,
        AdminTripStatusFilter.FULL,
        AdminTripStatusFilter.DEPARTED,
    },
)

#: Filters answered by counting bookings rather than by reading a column.
_OCCUPANCY_FILTERS = frozenset({AdminTripStatusFilter.ACTIVE, AdminTripStatusFilter.FULL})

#: Columns that exist only while the dispatcher page is still one row per segment.
_SEGMENT_ONLY_COLUMNS = frozenset({"position", "booked_seats"})

#: Re-selected from the segment table on the way through, so the base CTE's own copy is dropped.
_TRIP_ID_COLUMN = "trip_id"

#: The aggregate the occupancy filter is decided by; the page itself never returns it.
_MAX_LOAD_COLUMN = "max_load"


def _columns_except(source: CTE, names: Container[str]) -> list[ColumnElement[Any]]:
    """Return one CTE's columns in order, minus the ones named."""
    return [column for column in source.c if column.name not in names]


def _admin_trip_conditions(
    *,
    now: datetime,
    query: str | None,
    status: AdminTripStatusFilter,
    first_departure: ColumnElement[datetime | None],
    departure_from: datetime | None,
    departure_to: datetime | None,
    route_id: UUID | None,
    vehicle_id: UUID | None,
    driver_id: UUID | None,
) -> list[ColumnElement[bool]]:
    """Build indexable dispatcher filters shared by the materialized page CTE."""
    conditions = _admin_trip_search_conditions(query)

    if route_id is not None:
        conditions.append(col(Trip.route_id) == route_id)
    if vehicle_id is not None:
        conditions.append(col(Trip.vehicle_id) == vehicle_id)
    if driver_id is not None:
        conditions.append(col(Trip.driver_id) == driver_id)
    if status in _SCHEDULED_ONLY_FILTERS:
        conditions.append(col(Trip.status) == TripStatus.SCHEDULED)
    elif status is AdminTripStatusFilter.CANCELLED:
        conditions.append(col(Trip.status) == TripStatus.CANCELLED)
    if status in _OCCUPANCY_FILTERS:
        conditions.append(first_departure > now)
    elif status is AdminTripStatusFilter.DEPARTED:
        conditions.append(first_departure <= now)
    if departure_from is not None:
        conditions.append(first_departure >= departure_from)
    if departure_to is not None:
        # Half-open, like every other date window in this file: one day is
        # [00:00, next 00:00) rather than a bound ending at 23:59:59.
        conditions.append(first_departure < departure_to)
    return conditions


class TripRepository:
    """Load and persist trip aggregates."""

    @staticmethod
    async def lock_schedule(
        session: AsyncSession,
        *,
        vehicle_id: UUID | None,
        driver_id: UUID | None,
    ) -> None:
        """Serialize everyone asking whether this bus and this driver are free.

        There is nothing to lock `FOR UPDATE` here: the answer is read from other trips' rows,
        and the row that would break the rule does not exist yet — an uncommitted insert is
        invisible to the reader that would have refused it. The two names are locked instead,
        so the check and the write that follows it happen for one request at a time.
        """
        keys = []
        if vehicle_id is not None:
            keys.append(AdvisoryLock.VEHICLE.over(vehicle_id))
        if driver_id is not None:
            keys.append(AdvisoryLock.DRIVER.over(driver_id))
        await advisory_xact_lock(session, *keys)

    @staticmethod
    async def get(session: AsyncSession, trip_id: UUID, *, for_update: bool = False) -> Trip | None:
        """Return one trip by id, optionally locked for seat-safe mutation."""
        return await get_row(session, Trip, trip_id, for_update=for_update)

    @staticmethod
    async def list_by_ids(session: AsyncSession, trip_ids: Sequence[UUID]) -> Sequence[Trip]:
        """Return the named trips, so a page of bookings can name their crews in one read."""
        if not trip_ids:
            return ()
        stmt = select(Trip).where(col(Trip.trip_id).in_(trip_ids))
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_public_page(
        session: AsyncSession,
        *,
        boardable_after: datetime,
        limit: int,
        origin: str | None,
        destination: str | None,
        departure_from: datetime | None,
        departure_to: datetime | None,
        sort: TripListSort,
        after_departure_at: datetime | None = None,
        after_trip_id: UUID | None = None,
        after_price: Decimal | None = None,
    ) -> Sequence[PublicTripCandidateDTO]:
        """Return one keyset-paginated page after all public-feed filters."""
        origin_stop = aliased(TripStop, name="origin_stop")
        destination_stop = aliased(TripStop, name="destination_stop")

        interval_segment_loads = (
            sa_select(
                func.coalesce(func.sum(col(Booking.seats_count)), 0).label("booked_seats"),
            )
            .select_from(TripSegment)
            .outerjoin(
                Booking,
                and_(
                    col(Booking.trip_id) == col(TripSegment.trip_id),
                    col(Booking.from_position) <= col(TripSegment.position),
                    col(Booking.to_position) > col(TripSegment.position),
                    active_booking_condition(),
                ),
            )
            .where(
                col(TripSegment.trip_id) == col(Trip.trip_id),
                col(TripSegment.position) >= col(origin_stop.position),
                col(TripSegment.position) < col(destination_stop.position),
            )
            .group_by(col(TripSegment.position))
            .correlate(Trip, origin_stop, destination_stop)
            .subquery("interval_segment_loads")
        )
        interval_load = (
            sa_select(
                func.coalesce(func.max(interval_segment_loads.c.booked_seats), 0).label("max_load"),
            )
            .select_from(interval_segment_loads)
            .lateral("interval_load")
        )
        last_position = (
            select(func.max(col(TripStop.position)))
            .where(col(TripStop.trip_id) == col(Trip.trip_id))
            .correlate(Trip)
            .scalar_subquery()
        )
        free_seats = (col(Trip.total_seats) - interval_load.c.max_load).label("free_seats")

        boardable = partial(
            _boardable_at,
            boardable_after=boardable_after,
            departure_from=departure_from,
            departure_to=departure_to,
        )
        conditions = [
            col(Trip.status) == TripStatus.SCHEDULED,
            col(origin_stop.position) < col(destination_stop.position),
            col(destination_stop.dropoff_allowed).is_(True),
            col(destination_stop.arrival_at).is_not(None),
            *boardable(origin_stop),
        ]
        if origin is not None:
            first_origin_pos = (
                select(func.min(col(TripStop.position)))
                .join(City, col(City.city_id) == col(TripStop.city_id))
                .where(
                    col(TripStop.trip_id) == col(Trip.trip_id),
                    _city_name_matches(origin),
                    *boardable(TripStop),
                )
                .correlate(Trip)
                .scalar_subquery()
            )
            conditions.append(col(origin_stop.position) == first_origin_pos)
        else:
            conditions.append(col(origin_stop.position) == 0)

        if destination is not None:
            first_dest_pos = (
                select(func.min(col(TripStop.position)))
                .join(City, col(City.city_id) == col(TripStop.city_id))
                .where(
                    col(TripStop.trip_id) == col(Trip.trip_id),
                    _city_name_matches(destination),
                    col(TripStop.position) > col(origin_stop.position),
                    col(TripStop.dropoff_allowed).is_(True),
                )
                .correlate(Trip, origin_stop)
                .scalar_subquery()
            )
            conditions.append(col(destination_stop.position) == first_dest_pos)
        else:
            conditions.append(col(destination_stop.position) == last_position)

        if after_departure_at is not None and after_trip_id is not None:
            if sort is TripListSort.PRICE:
                if after_price is None:
                    msg = "price cursor requires a price"
                    raise ValueError(msg)
                conditions.append(
                    or_(
                        col(TripPrice.amount) > after_price,
                        and_(
                            col(TripPrice.amount) == after_price,
                            col(origin_stop.departure_at) > after_departure_at,
                        ),
                        and_(
                            col(TripPrice.amount) == after_price,
                            col(origin_stop.departure_at) == after_departure_at,
                            col(Trip.trip_id) > after_trip_id,
                        ),
                    ),
                )
            else:
                conditions.append(
                    or_(
                        col(origin_stop.departure_at) > after_departure_at,
                        and_(
                            col(origin_stop.departure_at) == after_departure_at,
                            col(Trip.trip_id) > after_trip_id,
                        ),
                    ),
                )

        stmt = (
            sa_select(
                col(Trip.trip_id).label("trip_id"),
                col(origin_stop.trip_stop_id).label("from_stop_id"),
                col(destination_stop.trip_stop_id).label("to_stop_id"),
                col(origin_stop.name).label("origin"),
                col(destination_stop.name).label("destination"),
                col(origin_stop.departure_at).label("departure_at"),
                col(destination_stop.arrival_at).label("arrival_at"),
                col(TripPrice.amount).label("price"),
                free_seats,
                (col(destination_stop.position) - col(origin_stop.position) - 1).label("intermediate_stops"),
                col(Vehicle.vehicle_id).label("vehicle_id"),
                col(Vehicle.name).label("vehicle_name"),
                col(Vehicle.plate).label("vehicle_plate"),
            )
            .select_from(Trip)
            .join(origin_stop, col(origin_stop.trip_id) == col(Trip.trip_id))
            .join(destination_stop, col(destination_stop.trip_id) == col(Trip.trip_id))
            .join(Vehicle, col(Vehicle.vehicle_id) == col(Trip.vehicle_id))
            .join(
                TripPrice,
                and_(
                    col(TripPrice.trip_id) == col(Trip.trip_id),
                    col(TripPrice.from_stop_id) == col(origin_stop.trip_stop_id),
                    col(TripPrice.to_stop_id) == col(destination_stop.trip_stop_id),
                ),
            )
            .join(
                interval_load,
                true(),
            )
            .where(*conditions, free_seats > 0)
        )
        if sort is TripListSort.PRICE:
            stmt = stmt.order_by(col(TripPrice.amount), col(origin_stop.departure_at), col(Trip.trip_id))
        else:
            stmt = stmt.order_by(col(origin_stop.departure_at), col(Trip.trip_id))
        rows = (await session.execute(stmt.limit(limit))).all()
        return tuple(
            PublicTripCandidateDTO(
                trip_id=row.trip_id,
                from_stop_id=row.from_stop_id,
                to_stop_id=row.to_stop_id,
                origin=row.origin,
                destination=row.destination,
                departure_at=row.departure_at,
                arrival_at=row.arrival_at,
                price=row.price,
                free_seats=int(row.free_seats),
                intermediate_stops=row.intermediate_stops,
                vehicle=_joined_vehicle(row),
            )
            for row in rows
        )

    @staticmethod
    async def list_all_page(
        session: AsyncSession,
        *,
        now: datetime,
        limit: int,
        offset: int,
        query: str | None = None,
        status: AdminTripStatusFilter = AdminTripStatusFilter.ALL,
        departure_from: datetime | None = None,
        departure_to: datetime | None = None,
        route_id: UUID | None = None,
        vehicle_id: UUID | None = None,
        driver_id: UUID | None = None,
    ) -> tuple[Sequence[AdminTripPageCandidateDTO], Sequence[AdminTripSegmentCandidateDTO], int]:
        """Return a lean dispatcher page and segment loads in two bounded queries."""
        first_stop = aliased(TripStop, name="admin_first_stop")
        last_stop = aliased(TripStop, name="admin_last_stop")
        last_position = (
            select(func.max(col(TripStop.position)))
            .where(col(TripStop.trip_id) == col(Trip.trip_id))
            .correlate(Trip)
            .scalar_subquery()
        )
        conditions = _admin_trip_conditions(
            now=now,
            query=query,
            status=status,
            first_departure=cast("ColumnElement[datetime | None]", col(first_stop.departure_at)),
            departure_from=departure_from,
            departure_to=departure_to,
            route_id=route_id,
            vehicle_id=vehicle_id,
            driver_id=driver_id,
        )

        future_group = case((col(first_stop.departure_at) >= now, 0), else_=1).label("future_group")
        base = (
            sa_select(
                col(Trip.trip_id).label("trip_id"),
                col(first_stop.name).label("origin"),
                col(last_stop.name).label("destination"),
                col(first_stop.departure_at).label("departure_at"),
                col(last_stop.arrival_at).label("arrival_at"),
                col(TripPrice.amount).label("price"),
                col(Trip.total_seats).label("total_seats"),
                col(Trip.status).label("status"),
                col(Trip.route_id).label("route_id"),
                col(Route.name).label("route_name"),
                col(Vehicle.vehicle_id).label("vehicle_id"),
                col(Vehicle.name).label("vehicle_name"),
                col(Vehicle.plate).label("vehicle_plate"),
                col(Driver.driver_id).label("driver_id"),
                col(Driver.last_name).label("driver_last_name"),
                col(Driver.first_name).label("driver_first_name"),
                col(Driver.middle_name).label("driver_middle_name"),
                col(Driver.phone).label("driver_phone"),
                future_group,
            )
            .select_from(Trip)
            # The route is outer-joined because a trip outlives the route it came from;
            # the bus and the driver are not: both keys are NOT NULL behind RESTRICT, so
            # the rows are always there and `_joined_vehicle`/`_joined_driver` never face
            # a half-empty run.
            .outerjoin(Route, col(Route.route_id) == col(Trip.route_id))
            .join(Vehicle, col(Vehicle.vehicle_id) == col(Trip.vehicle_id))
            .join(Driver, col(Driver.driver_id) == col(Trip.driver_id))
            .join(
                first_stop,
                and_(col(first_stop.trip_id) == col(Trip.trip_id), col(first_stop.position) == 0),
            )
            .join(
                last_stop,
                and_(
                    col(last_stop.trip_id) == col(Trip.trip_id),
                    col(last_stop.position) == last_position,
                ),
            )
            .join(
                TripPrice,
                and_(
                    col(TripPrice.trip_id) == col(Trip.trip_id),
                    col(TripPrice.from_stop_id) == col(first_stop.trip_stop_id),
                    col(TripPrice.to_stop_id) == col(last_stop.trip_stop_id),
                ),
            )
            .where(
                col(first_stop.departure_at).is_not(None),
                col(last_stop.arrival_at).is_not(None),
                *conditions,
            )
            .cte("admin_trip_base")
        )

        filtered = base
        if status in _OCCUPANCY_FILTERS:
            # Every column of the card has to survive the trip through both CTEs, and in a
            # `GROUP BY` query that means naming each one twice more. Carried by reference
            # rather than re-listed: a new column on the card is then a change in one place,
            # and a `SELECT` that quietly disagrees with its own `GROUP BY` stops being
            # possible to write.
            carried = _columns_except(base, {_TRIP_ID_COLUMN})
            segment_loads = (
                sa_select(
                    col(TripSegment.trip_id).label("trip_id"),
                    col(TripSegment.position).label("position"),
                    *carried,
                    func.coalesce(func.sum(col(Booking.seats_count)), 0).label("booked_seats"),
                )
                .select_from(TripSegment)
                .join(base, base.c.trip_id == col(TripSegment.trip_id))
                .outerjoin(
                    Booking,
                    and_(
                        col(Booking.trip_id) == col(TripSegment.trip_id),
                        col(Booking.from_position) <= col(TripSegment.position),
                        col(Booking.to_position) > col(TripSegment.position),
                        active_booking_condition(),
                    ),
                )
                .group_by(col(TripSegment.trip_id), col(TripSegment.position), *carried)
                .cte("admin_segment_loads")
            )
            per_trip = _columns_except(segment_loads, _SEGMENT_ONLY_COLUMNS)
            maximum_load = func.max(segment_loads.c.booked_seats).label(_MAX_LOAD_COLUMN)
            capacity_condition = (
                maximum_load < segment_loads.c.total_seats
                if status is AdminTripStatusFilter.ACTIVE
                else maximum_load >= segment_loads.c.total_seats
            )
            filtered = (
                sa_select(*per_trip, maximum_load)
                .select_from(segment_loads)
                .group_by(*per_trip)
                .having(capacity_condition)
                .cte("admin_filtered_trips")
                .prefix_with("MATERIALIZED")
            )

        page = (
            sa_select(filtered)
            .order_by(filtered.c.future_group, filtered.c.departure_at, filtered.c.trip_id)
            .limit(limit)
            .offset(offset)
            .cte("admin_trip_page")
        )
        totals = sa_select(func.count().label("total")).select_from(filtered).cte("admin_trip_total")
        page_stmt = (
            # The count comes from the left side, so a page beyond the last one still answers
            # with a total instead of an empty result the caller cannot page back from.
            sa_select(totals.c.total, *_columns_except(page, {_MAX_LOAD_COLUMN}))
            .select_from(totals)
            .outerjoin(page, true())
            .order_by(page.c.future_group, page.c.departure_at, page.c.trip_id)
        )
        page_rows = (await session.execute(page_stmt)).all()
        total = int(page_rows[0].total) if page_rows else 0
        trips = tuple(
            AdminTripPageCandidateDTO(
                trip_id=row.trip_id,
                origin=row.origin,
                destination=row.destination,
                departure_at=row.departure_at,
                arrival_at=row.arrival_at,
                price=row.price,
                total_seats=row.total_seats,
                status=row.status,
                route_id=row.route_id,
                route_name=row.route_name,
                vehicle=_joined_vehicle(row),
                driver=_joined_driver(row),
            )
            for row in page_rows
            if row.trip_id is not None
        )
        trip_ids = tuple(trip.trip_id for trip in trips)
        segments = await TripRepository.list_admin_segment_loads(session, trip_ids)
        return trips, segments, total

    @staticmethod
    async def list_route_trip_dates(
        session: AsyncSession,
        route_id: UUID,
        *,
        departure_from: datetime,
        departure_to: datetime,
    ) -> Sequence[RouteTripDateRowDTO]:
        """Return every trip generated from one route that leaves inside a window.

        Cancelled trips are included: the dispatcher has to see that the date was already
        worked on, and deciding what a cancellation means for a regeneration is the caller's
        business rule, not a query's.
        """
        first_stop = aliased(TripStop, name="route_dates_first_stop")
        stmt = (
            sa_select(
                col(Trip.trip_id).label("trip_id"),
                col(first_stop.departure_at).label("departure_at"),
                col(Trip.status).label("status"),
            )
            .select_from(Trip)
            .join(
                first_stop,
                and_(col(first_stop.trip_id) == col(Trip.trip_id), col(first_stop.position) == 0),
            )
            .where(
                col(Trip.route_id) == route_id,
                col(first_stop.departure_at).is_not(None),
                col(first_stop.departure_at) >= departure_from,
                col(first_stop.departure_at) < departure_to,
            )
            .order_by(col(first_stop.departure_at))
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            RouteTripDateRowDTO(trip_id=row.trip_id, departure_at=row.departure_at, status=row.status)
            for row in rows
        )

    @staticmethod
    async def list_route_trips(
        session: AsyncSession,
        route_id: UUID,
        *,
        departing_after: datetime,
    ) -> Sequence[Trip]:
        """Return the still-scheduled trips of one route that have not departed yet.

        Ordered by departure so a resync reports its work in the order a dispatcher reads a
        calendar. Trips already under way or cancelled are none of a template's business.
        """
        first_stop = aliased(TripStop, name="route_trips_first_stop")
        stmt = (
            select(Trip)
            .join(
                first_stop, and_(col(first_stop.trip_id) == col(Trip.trip_id), col(first_stop.position) == 0)
            )
            .where(
                col(Trip.route_id) == route_id,
                col(Trip.status) == TripStatus.SCHEDULED,
                col(first_stop.departure_at) > departing_after,
            )
            .order_by(col(first_stop.departure_at))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def route_has_trips(session: AsyncSession, route_id: UUID) -> bool:
        """Return whether any trip still points at this route, cancelled and past ones too."""
        stmt = select(col(Trip.trip_id)).where(col(Trip.route_id) == route_id).limit(1)
        return (await session.execute(stmt)).first() is not None

    @staticmethod
    async def list_overlapping(
        session: AsyncSession,
        *,
        vehicle_id: UUID | None,
        driver_id: UUID | None,
        starts_at: datetime,
        ends_at: datetime,
        exclude_trip_id: UUID | None,
    ) -> Sequence[OverlappingTripDTO]:
        """Return live trips whose own window overlaps this one and shares its bus or driver.

        A trip has no start and end of its own — they are the first departure and the last
        arrival among its stops — so the window is built here in one CTE rather than read off
        a column. Touching intervals are not an overlap: strict comparisons let an 11:40
        arrival be followed by an 11:40 departure, which is a normal working day.
        """
        if vehicle_id is None and driver_id is None:
            return ()
        shared = []
        if vehicle_id is not None:
            shared.append(col(Trip.vehicle_id) == vehicle_id)
        if driver_id is not None:
            shared.append(col(Trip.driver_id) == driver_id)
        conditions = [col(Trip.status) != TripStatus.CANCELLED, or_(*shared)]
        if exclude_trip_id is not None:
            conditions.append(col(Trip.trip_id) != exclude_trip_id)

        windows = (
            sa_select(
                col(Trip.trip_id).label("trip_id"),
                col(Trip.vehicle_id).label("vehicle_id"),
                col(Trip.driver_id).label("driver_id"),
                func.min(col(TripStop.departure_at)).label("starts_at"),
                func.max(col(TripStop.arrival_at)).label("ends_at"),
            )
            .select_from(Trip)
            .join(TripStop, col(TripStop.trip_id) == col(Trip.trip_id))
            .where(*conditions)
            .group_by(col(Trip.trip_id))
            .cte("windows")
        )
        stmt = (
            sa_select(
                windows.c.trip_id,
                windows.c.vehicle_id,
                windows.c.driver_id,
                windows.c.starts_at,
                windows.c.ends_at,
            )
            .where(windows.c.starts_at < ends_at, windows.c.ends_at > starts_at)
            .order_by(windows.c.starts_at)
        )
        return tuple(
            OverlappingTripDTO(
                trip_id=row.trip_id,
                vehicle_id=row.vehicle_id,
                driver_id=row.driver_id,
                starts_at=row.starts_at,
                ends_at=row.ends_at,
            )
            for row in (await session.execute(stmt)).all()
        )

    @staticmethod
    async def get_route_name(session: AsyncSession, route_id: UUID) -> str | None:
        """Return the name of the route a trip was generated from, if it still exists."""
        stmt = sa_select(col(Route.name)).where(col(Route.route_id) == route_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def list_admin_segment_loads(
        session: AsyncSession,
        trip_ids: Sequence[UUID],
    ) -> Sequence[AdminTripSegmentCandidateDTO]:
        """Return current adjacent-segment loads for selected admin list rows."""
        if not trip_ids:
            return ()
        origin_stop = aliased(TripStop, name="admin_segment_origin")
        destination_stop = aliased(TripStop, name="admin_segment_destination")
        booked_seats = func.coalesce(func.sum(col(Booking.seats_count)), 0).label("booked_seats")
        stmt = (
            sa_select(
                col(TripSegment.trip_id).label("trip_id"),
                col(TripSegment.trip_segment_id).label("trip_segment_id"),
                col(TripSegment.position).label("position"),
                col(origin_stop.name).label("origin"),
                col(destination_stop.name).label("destination"),
                booked_seats,
            )
            .select_from(TripSegment)
            .join(origin_stop, col(origin_stop.trip_stop_id) == col(TripSegment.from_stop_id))
            .join(destination_stop, col(destination_stop.trip_stop_id) == col(TripSegment.to_stop_id))
            .outerjoin(
                Booking,
                and_(
                    col(Booking.trip_id) == col(TripSegment.trip_id),
                    col(Booking.from_position) <= col(TripSegment.position),
                    col(Booking.to_position) > col(TripSegment.position),
                    active_booking_condition(),
                ),
            )
            .where(col(TripSegment.trip_id).in_(trip_ids))
            .group_by(
                col(TripSegment.trip_id),
                col(TripSegment.trip_segment_id),
                col(TripSegment.position),
                col(origin_stop.name),
                col(destination_stop.name),
            )
            .order_by(col(TripSegment.trip_id), col(TripSegment.position))
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            AdminTripSegmentCandidateDTO(
                trip_id=row.trip_id,
                trip_segment_id=row.trip_segment_id,
                position=row.position,
                origin=row.origin,
                destination=row.destination,
                booked_seats=int(row.booked_seats),
            )
            for row in rows
        )

    @staticmethod
    async def list_stops(session: AsyncSession, trip_id: UUID) -> Sequence[TripStop]:
        """Return one trip's ordered stops."""
        stmt = select(TripStop).where(col(TripStop.trip_id) == trip_id).order_by(col(TripStop.position))
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_stops_for_trips(session: AsyncSession, trip_ids: Sequence[UUID]) -> Sequence[TripStop]:
        """Return ordered stops for a batch of trips."""
        if not trip_ids:
            return ()
        stmt = (
            select(TripStop)
            .where(col(TripStop.trip_id).in_(trip_ids))
            .order_by(col(TripStop.trip_id), col(TripStop.position))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_prices(session: AsyncSession, trip_id: UUID) -> Sequence[TripPrice]:
        """Return one trip's full OD price matrix."""
        stmt = (
            select(TripPrice)
            .where(col(TripPrice.trip_id) == trip_id)
            .order_by(col(TripPrice.from_position), col(TripPrice.to_position))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_segments(session: AsyncSession, trip_id: UUID) -> Sequence[TripSegment]:
        """Return one trip's adjacent physical segments."""
        stmt = (
            select(TripSegment).where(col(TripSegment.trip_id) == trip_id).order_by(col(TripSegment.position))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        total_seats: int,
        vehicle_id: UUID,
        driver_id: UUID,
        route_id: UUID | None = None,
    ) -> Trip:
        """Insert one scheduled trip root."""
        trip = Trip(total_seats=total_seats, route_id=route_id, vehicle_id=vehicle_id, driver_id=driver_id)
        session.add(trip)
        await session.flush()
        return trip

    @staticmethod
    async def create_stops(
        session: AsyncSession,
        *,
        trip_id: UUID,
        stops: Sequence[NewTripStopDTO],
    ) -> Sequence[TripStop]:
        """Insert all ordered stops for a trip, already resolved against the dictionary."""
        records = [
            TripStop(
                trip_id=trip_id,
                position=stop.position,
                city_id=stop.city_id,
                stop_id=stop.stop_id,
                name=stop.name.strip(),
                arrival_at=stop.arrival_at,
                departure_at=stop.departure_at,
                pickup_allowed=stop.pickup_allowed,
                dropoff_allowed=stop.dropoff_allowed,
            )
            for stop in stops
        ]
        session.add_all(records)
        await session.flush()
        return tuple(records)

    @staticmethod
    async def create_segments(
        session: AsyncSession,
        *,
        trip_id: UUID,
        stops: Sequence[TripStop],
    ) -> Sequence[TripSegment]:
        """Insert the N-1 adjacent segments implied by an ordered stop list."""
        records = [
            TripSegment(
                trip_id=trip_id,
                position=origin.position,
                to_position=destination.position,
                from_stop_id=origin.trip_stop_id,
                to_stop_id=destination.trip_stop_id,
            )
            for origin, destination in pairwise(stops)
        ]
        session.add_all(records)
        await session.flush()
        return tuple(records)

    @staticmethod
    async def create_prices(
        session: AsyncSession,
        *,
        trip_id: UUID,
        stops: Sequence[TripStop],
        prices: Sequence[NewTripPriceDTO],
    ) -> Sequence[TripPrice]:
        """Insert every cell of a trip's full OD matrix."""
        stop_by_position = {stop.position: stop for stop in stops}
        records = [
            TripPrice(
                trip_id=trip_id,
                from_stop_id=stop_by_position[price.from_position].trip_stop_id,
                to_stop_id=stop_by_position[price.to_position].trip_stop_id,
                from_position=price.from_position,
                to_position=price.to_position,
                amount=price.amount,
            )
            for price in prices
        ]
        session.add_all(records)
        await session.flush()
        return tuple(records)

    @staticmethod
    async def update_root(
        session: AsyncSession,
        trip: Trip,
        *,
        total_seats: int,
        vehicle_id: UUID,
        driver_id: UUID,
        bump_price_revision: bool,
    ) -> Trip:
        """Update root-level content, bump `version`, and bump `price_revision` when repriced."""
        trip.total_seats = total_seats
        trip.vehicle_id = vehicle_id
        trip.driver_id = driver_id
        trip.version += 1
        if bump_price_revision:
            trip.price_revision += 1
        session.add(trip)
        await session.flush()
        await session.refresh(trip)
        return trip

    @staticmethod
    async def delete_prices(session: AsyncSession, trip_id: UUID) -> None:
        """Delete all OD prices of one trip."""
        await session.execute(delete(TripPrice).where(col(TripPrice.trip_id) == trip_id))

    @staticmethod
    async def delete_segments(session: AsyncSession, trip_id: UUID) -> None:
        """Delete all adjacent segments of one trip."""
        await session.execute(delete(TripSegment).where(col(TripSegment.trip_id) == trip_id))

    @staticmethod
    async def delete_stops(session: AsyncSession, trip_id: UUID) -> None:
        """Delete all stops of one trip after bookings have been ruled out."""
        await session.execute(delete(TripStop).where(col(TripStop.trip_id) == trip_id))

    @staticmethod
    async def set_status(session: AsyncSession, trip: Trip, *, status: TripStatus) -> Trip:
        """Persist one trip status transition."""
        trip.status = status
        session.add(trip)
        await session.flush()
        await session.refresh(trip)
        return trip

    @staticmethod
    async def delete(session: AsyncSession, trip: Trip) -> None:
        """Delete one trip root and its cascade-owned children."""
        await session.delete(trip)
        await session.flush()
