"""Typed contracts for repeating route templates."""

from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.application.drivers.models import DriverPublicDTO
from backend.application.errors import RequestInvalidError
from backend.application.trips.pricing import sellable_pairs
from backend.application.types.constants import (
    DEFAULT_CURRENCY,
    POINT_MAX_LENGTH,
    PRICE_DECIMAL_PLACES,
    PRICE_MAX_DIGITS,
    ROUTE_GENERATE_MAX_DATES,
    SEATS_MAX_COUNT,
    TRIP_MAX_STOPS,
    TRIP_MIN_STOPS,
)
from backend.application.types.enums import TripStatus
from backend.application.types.naming import normalize_name
from backend.application.vehicles.models import VehiclePublicDTO


def route_name(value: str) -> str:
    """Refuse a name made only of spaces.

    `min_length` counts characters, and a space is one. A route is picked out of a list by
    its name, so a blank one leaves a row nobody can tell from the next. Attached wherever a
    dispatcher types a route name — creating one, editing one, copying one — because a rule
    that is only checked on some of those doors is not a rule.
    """
    if not value.strip():
        raise RequestInvalidError(message="название маршрута не может быть пустым")
    return value


class RouteModel(BaseModel):
    """Strict immutable base for route contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class RouteStopDefinitionDTO(RouteModel):
    """One stop of a route at a time of day."""

    city: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Settlement from the dictionary")
    stop: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Boarding point inside the city")
    arrival_time: time | None = Field(
        default=None, description="Local arrival time; omitted at the first stop"
    )
    departure_time: time | None = Field(
        default=None, description="Local departure time; omitted at the last stop"
    )
    day_offset: int = Field(
        default=0,
        ge=0,
        le=7,
        description="Whole days after the departure date of the first stop",
    )
    pickup_allowed: bool = Field(default=True, description="Passengers may board at this stop")
    dropoff_allowed: bool = Field(default=True, description="Passengers may alight at this stop")

    @property
    def arrival_key(self) -> tuple[int, time] | None:
        """Return a comparable position on the timeline for the arrival, if any."""
        return None if self.arrival_time is None else (self.day_offset, self.arrival_time)

    @property
    def departure_key(self) -> tuple[int, time] | None:
        """Return a comparable position on the timeline for the departure, if any."""
        return None if self.departure_time is None else (self.day_offset, self.departure_time)

    @model_validator(mode="after")
    def validate_stop(self) -> "RouteStopDefinitionDTO":
        """Require named dictionary entries and non-negative dwell time."""
        if not self.city.strip():
            raise RequestInvalidError(message="город остановки не может быть пустым")
        if not self.stop.strip():
            raise RequestInvalidError(message="название остановки не может быть пустым")
        if (
            self.arrival_time is not None
            and self.departure_time is not None
            and self.arrival_time > self.departure_time
        ):
            raise RequestInvalidError(
                message="время прибытия на остановку не может быть позже отправления; "
                "стоянку через полночь задайте вручную в самом рейсе",
            )
        return self


class RoutePriceDefinitionDTO(RouteModel):
    """One cell of the route's full origin-destination price matrix."""

    from_position: int = Field(ge=0, description="Origin stop position")
    to_position: int = Field(ge=1, description="Destination stop position")
    amount: Decimal = Field(
        ge=Decimal(0),
        max_digits=PRICE_MAX_DIGITS,
        decimal_places=PRICE_DECIMAL_PLACES,
        description=f"Per-seat price in {DEFAULT_CURRENCY}",
    )


class RouteDefinitionDTO(RouteModel):
    """Complete editable content of one route."""

    name: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Dispatcher-facing route name")
    stops: tuple[RouteStopDefinitionDTO, ...] = Field(
        min_length=TRIP_MIN_STOPS,
        max_length=TRIP_MAX_STOPS,
        description="Every stop this route can serve, in order",
    )
    prices: tuple[RoutePriceDefinitionDTO, ...] = Field(description="Complete OD price matrix over all stops")
    total_seats: int = Field(ge=1, le=SEATS_MAX_COUNT, description="Default sellable capacity")
    vehicle_id: UUID | None = Field(
        default=None,
        description="Vehicle this schedule is normally run with; generated trips start out with it",
    )
    driver_id: UUID | None = Field(
        default=None,
        description="Driver this schedule is normally run by; generated trips start out with them",
    )

    _check_name = field_validator("name")(route_name)

    @model_validator(mode="after")
    def validate_linear_route(self) -> "RouteDefinitionDTO":
        """Apply the same shape rules as a trip, on `(day_offset, time)` instead of a moment."""
        stop_keys = [(normalize_name(stop.city), normalize_name(stop.stop)) for stop in self.stops]
        if len(set(stop_keys)) != len(stop_keys):
            raise RequestInvalidError(message="остановки маршрута не должны повторяться")

        self._validate_schedule()
        self._validate_price_matrix()
        return self

    def _validate_schedule(self) -> None:
        """Require endpoint time rules and a non-decreasing timeline across stops."""
        first = self.stops[0]
        last = self.stops[-1]
        if first.arrival_time is not None or first.departure_time is None:
            raise RequestInvalidError(message="у первой остановки задаётся только время отправления")
        if last.arrival_time is None or last.departure_time is not None:
            raise RequestInvalidError(message="у последней остановки задаётся только время прибытия")
        if any(stop.arrival_time is None or stop.departure_time is None for stop in self.stops[1:-1]):
            raise RequestInvalidError(
                message="у промежуточной остановки обязательны время прибытия и отправления"
            )
        if first.day_offset != 0:
            raise RequestInvalidError(
                message="первая остановка маршрута отправляется в день рейса, без смещения"
            )
        if not first.pickup_allowed:
            raise RequestInvalidError(message="на первой остановке маршрута должна быть разрешена посадка")
        if not last.dropoff_allowed:
            raise RequestInvalidError(message="на последней остановке маршрута должна быть разрешена высадка")

        for previous, current in zip(self.stops, self.stops[1:], strict=False):
            if (
                previous.departure_key is not None
                and current.arrival_key is not None
                and previous.departure_key > current.arrival_key
            ):
                raise RequestInvalidError(
                    message="время следующей остановки должно быть не раньше отправления с предыдущей; "
                    "для рейса через полночь увеличьте смещение дня",
                )

    def _validate_price_matrix(self) -> None:
        """Require every sellable stop pair to be priced exactly once.

        Same rule as a trip's, on the same function: a route whose fares did not line up
        with what its trips accept would fail only later, one generated date at a time.
        """
        expected_pairs = sellable_pairs(self.stops)
        actual_pairs = {(price.from_position, price.to_position) for price in self.prices}
        if len(actual_pairs) != len(self.prices):
            raise RequestInvalidError(message="OD-матрица содержит повторяющиеся пары остановок")
        if actual_pairs != expected_pairs:
            missing = len(expected_pairs - actual_pairs)
            unexpected = len(actual_pairs - expected_pairs)
            raise RequestInvalidError(
                message="OD-матрица должна содержать каждую доступную для продажи пару ровно один раз "
                f"(пропущено: {missing}, лишних: {unexpected})",
            )


class RouteStopResultDTO(RouteModel):
    """One persisted route stop returned by the API."""

    route_stop_id: UUID
    position: int
    name: str
    city: str
    stop: str
    arrival_time: time | None
    departure_time: time | None
    day_offset: int
    pickup_allowed: bool
    dropoff_allowed: bool


class RoutePriceResultDTO(RouteModel):
    """One persisted route price returned by the API."""

    route_price_id: UUID
    from_position: int
    to_position: int
    amount: Decimal


class RouteResultDTO(RouteModel):
    """One complete route as shown to the dispatcher."""

    route_id: UUID
    name: str
    total_seats: int
    is_archived: bool = False
    stops: tuple[RouteStopResultDTO, ...]
    prices: tuple[RoutePriceResultDTO, ...]
    created_at: datetime
    updated_at: datetime
    vehicle: VehiclePublicDTO | None = Field(
        default=None, description="Vehicle this route is normally run with"
    )
    driver: DriverPublicDTO | None = Field(default=None, description="Driver this route is normally run by")


class RouteListItemDTO(RouteModel):
    """Lean route card for the dispatcher listing."""

    route_id: UUID
    name: str
    origin: str
    destination: str
    departure_time: time
    arrival_time: time
    arrival_day_offset: int
    stop_count: int
    total_seats: int
    is_archived: bool = False
    vehicle_name: str | None = Field(default=None, description="Vehicle this route is normally run with")
    driver_name: str | None = Field(default=None, description="Driver this route is normally run by")


class RouteListResultDTO(RouteModel):
    """A page of routes."""

    items: tuple[RouteListItemDTO, ...]
    total: int
    limit: int
    offset: int


class RouteCreateCommandDTO(RouteModel):
    """Validated route creation input."""

    definition: RouteDefinitionDTO = Field(description="Complete content of the new route")


class RouteUpdateCommandDTO(RouteModel):
    """Whole-content route replacement."""

    definition: RouteDefinitionDTO = Field(description="Complete replacement content of the route")


class RouteDuplicateCommandDTO(RouteModel):
    """Copy one route under a new name, optionally as the run back."""

    name: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Name of the copy")
    reverse: bool = Field(
        default=False,
        description="Walk the stops backwards and mirror the fare matrix",
    )


class RouteTripSkipReason(StrEnum):
    """Why one requested date produced no trip."""

    ALREADY_EXISTS = "already_exists"
    IN_PAST = "in_past"
    INVALID = "invalid"


class RouteTripsGenerateCommandDTO(RouteModel):
    """Validated bulk-generation input: one trip per requested date."""

    dates: tuple[date, ...] = Field(
        min_length=1,
        max_length=ROUTE_GENERATE_MAX_DATES,
        description="Local dates the first stop departs on",
    )
    skipped_positions: tuple[Annotated[int, Field(ge=0)], ...] = Field(
        default=(),
        max_length=TRIP_MAX_STOPS,
        description="Route stop positions none of these runs serve",
    )
    total_seats: int | None = Field(
        default=None,
        ge=1,
        le=SEATS_MAX_COUNT,
        description="Capacity override for this batch; the route's own value is used when omitted",
    )
    vehicle_id: UUID | None = Field(
        default=None,
        description="Vehicle for this batch; only read when `inherit_vehicle` is false",
    )
    inherit_vehicle: bool = Field(
        default=True,
        description=(
            "True takes the route's own vehicle. False takes `vehicle_id` literally, so a "
            "batch can also be generated with no vehicle at all from a route that has one"
        ),
    )
    driver_id: UUID | None = Field(
        default=None,
        description="Driver for this batch; only read when `inherit_driver` is false",
    )
    inherit_driver: bool = Field(
        default=True,
        description=(
            "True takes the route's own driver. False takes `driver_id` literally, so one "
            "batch can be handed to a stand-in without touching the schedule itself"
        ),
    )

    @field_validator("dates", mode="after")
    @classmethod
    def collapse_dates(cls, value: tuple[date, ...]) -> tuple[date, ...]:
        """Collapse repeated dates and keep the batch in calendar order.

        The length bound is checked before this runs, so a payload cannot smuggle in a
        larger batch by padding it with duplicates.
        """
        return tuple(sorted(set(value)))


class GeneratedTripDTO(RouteModel):
    """One trip created by a bulk generation run."""

    travel_date: date
    trip_id: UUID
    departure_at: datetime


class SkippedTripDTO(RouteModel):
    """One requested date the run deliberately produced nothing for."""

    travel_date: date
    reason: RouteTripSkipReason
    message: str


class RouteTripsGenerateResultDTO(RouteModel):
    """Outcome of one bulk generation run, date by date."""

    created: tuple[GeneratedTripDTO, ...]
    skipped: tuple[SkippedTripDTO, ...]


class RouteResyncSkipReason(StrEnum):
    """Why one future trip is left as it is when a route is re-applied."""

    HAS_BOOKINGS = "has_bookings"
    CUSTOMISED = "customised"
    INVALID = "invalid"


class RouteResyncTripDTO(RouteModel):
    """One future trip a route edit can be pushed into."""

    trip_id: UUID
    travel_date: date
    departure_at: datetime


class RouteResyncSkippedDTO(RouteModel):
    """One future trip left alone, and the reason a dispatcher can act on."""

    trip_id: UUID
    travel_date: date
    departure_at: datetime
    reason: RouteResyncSkipReason
    message: str


class RouteResyncPlanDTO(RouteModel):
    """What re-applying the route would do, shown before anything is written."""

    updatable: tuple[RouteResyncTripDTO, ...]
    skipped: tuple[RouteResyncSkippedDTO, ...]


class RouteResyncResultDTO(RouteModel):
    """What re-applying the route actually did."""

    updated: tuple[RouteResyncTripDTO, ...]
    skipped: tuple[RouteResyncSkippedDTO, ...]


class RouteTripDateDTO(RouteModel):
    """One date this route already has a trip on."""

    travel_date: date
    trip_id: UUID
    departure_at: datetime
    status: TripStatus


class RouteTripDateListDTO(RouteModel):
    """Every date in a window that already carries a trip from one route."""

    items: tuple[RouteTripDateDTO, ...]
