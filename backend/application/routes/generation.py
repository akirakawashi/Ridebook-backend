"""Laying a route's stops onto a calendar date, so a trip can be made from them.

A route says «08:00, arriving 06:10 the next day»; a trip says a moment in UTC. This
module is the translation, plus the two questions that have to be settled before it: which
stops survive being skipped, and what each of them is then allowed to do.

No session here on purpose. Everything a batch reads from the database is read once by the
service and handed over as a `GenerationContextDTO`, so placing sixty dates costs sixty
pure calls and not sixty round trips.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from backend.application.errors import TripValidationError
from backend.application.routes.roles import StopRolesDTO, stop_roles
from backend.application.trips.models import (
    TripDefinitionDTO,
    TripDraftDTO,
    TripPriceDefinitionDTO,
    TripStopDefinitionDTO,
)
from backend.application.trips.pricing import sellable_pairs
from backend.application.types.constants import LOCAL_TIME_ZONE
from backend.infrastructure.database.repositories import RouteStopRowDTO
from backend.infrastructure.database.tables import Route, RoutePrice


@dataclass(frozen=True, slots=True)
class GenerationContextDTO:
    """Everything a route contributes to its trips, read once for a whole batch.

    Only the calendar date changes between the trips of one run, so the surviving stops
    and their fares are resolved once and reused; a 60-date batch costs the same three
    reads as a single one.
    """

    route: Route
    kept: tuple[RouteStopRowDTO, ...]
    roles: tuple[StopRolesDTO, ...]
    prices: tuple[TripPriceDefinitionDTO, ...]

    @property
    def day_shift(self) -> int:
        """How many days the surviving stops move back to start on `travel_date`.

        `day_offset` counts from the route's own first stop, and while that stop is served
        the two starting points are the same — position 0 has offset zero by construction.
        Skip it on a route that crosses midnight and they part company: the run is laid down
        a day after the date it was asked for, and read back a day before it was written,
        which is one name meaning two things. Subtracting this measures the surviving stops
        from the first of them instead.
        """
        return self.kept[0].stop.day_offset


def generated_roles(kept: Sequence[RouteStopRowDTO]) -> tuple[StopRolesDTO, ...]:
    """Return what each surviving stop does for passengers inside the generated trip.

    Skipping an endpoint promotes its neighbour, and the promoted stop takes on the
    endpoint role whatever it did mid-route. So which pairs the trip can sell is not
    the route's own answer, and has to be settled here — before its fares are read and
    before its stops are placed on a date, which both depend on it.
    """
    last = len(kept) - 1
    return tuple(
        stop_roles(
            index,
            last,
            pickup_allowed=row.stop.pickup_allowed,
            dropoff_allowed=row.stop.dropoff_allowed,
        )
        for index, row in enumerate(kept)
    )


def subset_prices(
    kept: Sequence[RouteStopRowDTO],
    prices: Sequence[RoutePrice],
    roles: Sequence[StopRolesDTO],
) -> tuple[TripPriceDefinitionDTO, ...]:
    """Read the fares of the pairs this trip can sell out of the route's matrix."""
    amount_by_pair = {(price.from_position, price.to_position): price.amount for price in prices}
    subset = []
    for new_from, new_to in sorted(sellable_pairs(roles)):
        origin, destination = kept[new_from], kept[new_to]
        amount = amount_by_pair.get((origin.stop.position, destination.stop.position))
        if amount is None:
            raise TripValidationError(message=_missing_fare_message(origin, destination))
        subset.append(
            TripPriceDefinitionDTO(from_position=new_from, to_position=new_to, amount=amount),
        )
    return tuple(subset)


def draft_for(
    context: GenerationContextDTO,
    *,
    travel_date: date,
    total_seats: int,
    vehicle_id: UUID | None,
    driver_id: UUID | None,
) -> TripDraftDTO:
    """Place the route's stops on one calendar date, leaving the assignment as it comes."""
    return TripDraftDTO(
        stops=stops_for(context, travel_date=travel_date),
        prices=context.prices,
        total_seats=total_seats,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
    )


def definition_for(
    context: GenerationContextDTO,
    *,
    travel_date: date,
    total_seats: int,
    vehicle_id: UUID,
    driver_id: UUID,
) -> TripDefinitionDTO:
    """Place the route's stops on one calendar date, for a run that knows who drives it."""
    return TripDefinitionDTO(
        stops=stops_for(context, travel_date=travel_date),
        prices=context.prices,
        total_seats=total_seats,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
    )


def stops_for(context: GenerationContextDTO, *, travel_date: date) -> tuple[TripStopDefinitionDTO, ...]:
    """Lay the surviving route stops onto one calendar date."""
    last = len(context.kept) - 1
    return tuple(
        _trip_stop(
            row,
            context.roles[index],
            travel_date=travel_date,
            day_shift=context.day_shift,
            is_first=index == 0,
            is_last=index == last,
        )
        for index, row in enumerate(context.kept)
    )


def require_assignment(*, vehicle_id: UUID | None, driver_id: UUID | None) -> tuple[UUID, UUID]:
    """Refuse a batch that names no bus or nobody to drive it, saying which one is missing.

    The route is allowed to name neither — it is a schedule template. The runs made from
    it are not, so the choice has to happen somewhere, and the batch dialog is where the
    dispatcher already picks the vehicle and the seats.
    """
    if vehicle_id is None and driver_id is None:
        raise TripValidationError(message="выберите транспортное средство и водителя для этой партии рейсов")
    if vehicle_id is None:
        raise TripValidationError(message="выберите транспортное средство для этой партии рейсов")
    if driver_id is None:
        raise TripValidationError(message="выберите водителя для этой партии рейсов")
    return vehicle_id, driver_id


def _missing_fare_message(origin: RouteStopRowDTO, destination: RouteStopRowDTO) -> str:
    """Explain a fare the route never had, in terms of the stop that gained a new role.

    This is reachable through one door only: dropping an endpoint promotes its
    neighbour, and a promoted stop starts boarding or alighting where the route said it
    would not. The fares for that were never asked for, because in the full route
    nobody could buy them — so name the stop and what to add, rather than reporting a
    gap in a matrix the dispatcher believes they filled completely.
    """
    if not origin.stop.pickup_allowed:
        return (
            f"«{origin.stop.name}» в маршруте не берёт пассажиров на посадку — "
            "чтобы начинать с неё рейс, разрешите на ней посадку и задайте цены от неё"
        )
    if not destination.stop.dropoff_allowed:
        return (
            f"«{destination.stop.name}» в маршруте не высаживает пассажиров — "
            "чтобы заканчивать на ней рейс, разрешите на ней высадку и задайте цены до неё"
        )
    return "в матрице цен маршрута не хватает пары остановок"


def _trip_stop(
    row: RouteStopRowDTO,
    roles: StopRolesDTO,
    *,
    travel_date: date,
    day_shift: int,
    is_first: bool,
    is_last: bool,
) -> TripStopDefinitionDTO:
    """Place one route stop on the calendar, under the roles already settled for it.

    Skipping an endpoint promotes its neighbour, and a promoted stop inherits the whole
    endpoint shape — not just the single time it now reports, but the role too: the run
    has to be boardable where it starts and alightable where it ends, whatever that stop
    did in the middle of the full route. The roles arrive from `generated_roles` rather
    than being worked out again here, because the fares were already chosen by them.

    `day_shift` is what makes `travel_date` the date this run departs on rather than the date
    the full route would have left on: the offsets are counted from the first surviving stop,
    not from one this run never makes.
    """
    stop = row.stop

    def moment(value: time | None) -> datetime | None:
        if value is None:
            return None
        day = travel_date + timedelta(days=stop.day_offset - day_shift)
        local = datetime.combine(day, value, tzinfo=LOCAL_TIME_ZONE)
        return local.astimezone(UTC)

    arrival = None if is_first else moment(stop.arrival_time)
    departure = None if is_last else moment(stop.departure_time)
    return TripStopDefinitionDTO(
        name=row.stop.name,
        city=row.city_name,
        stop=row.stop_name,
        arrival_at=arrival,
        departure_at=departure,
        pickup_allowed=roles.pickup_allowed,
        dropoff_allowed=roles.dropoff_allowed,
    )
