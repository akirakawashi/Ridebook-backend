"""Typed commands and results for multi-stop trips."""

from datetime import datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.application.drivers.models import DriverPublicDTO
from backend.application.errors import RequestInvalidError
from backend.application.trips.pricing import sellable_pairs
from backend.application.types.constants import (
    DEFAULT_CURRENCY,
    POINT_MAX_LENGTH,
    PRICE_DECIMAL_PLACES,
    PRICE_MAX_DIGITS,
    SEATS_MAX_COUNT,
    STOP_LABEL_MAX_LENGTH,
    TRIP_MAX_STOPS,
    TRIP_MIN_STOPS,
)
from backend.application.types.enums import TripStatus
from backend.application.types.naming import normalize_name
from backend.application.vehicles.models import VehiclePublicDTO


class TripModel(BaseModel):
    """Strict immutable base for trip application contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TripStopDefinitionDTO(TripModel):
    """Editable schedule data for one ordered stop."""

    name: str = Field(
        default="",
        max_length=STOP_LABEL_MAX_LENGTH,
        description=(
            "Passenger-facing label. Read-only: on input it is ignored and recomputed from "
            "the dictionary entries behind `city` and `stop`, so a label can never disagree "
            "with the city passengers search by."
        ),
    )
    city: str = Field(
        min_length=1,
        max_length=POINT_MAX_LENGTH,
        description="Settlement from the dictionary — this is what passengers search by",
    )
    stop: str = Field(
        min_length=1,
        max_length=POINT_MAX_LENGTH,
        description="Boarding point inside the city; repeat the city name when it has only one",
    )
    arrival_at: AwareDatetime | None = Field(
        default=None,
        description="Timezone-aware arrival time; omitted at the first stop",
    )
    departure_at: AwareDatetime | None = Field(
        default=None,
        description="Timezone-aware departure time; omitted at the last stop",
    )
    pickup_allowed: bool = Field(default=True, description="Passengers may board at this stop")
    dropoff_allowed: bool = Field(default=True, description="Passengers may alight at this stop")

    @model_validator(mode="after")
    def validate_stop_times(self) -> "TripStopDefinitionDTO":
        """Require non-negative dwell time at a stop."""
        if not self.city.strip():
            raise RequestInvalidError(message="город остановки не может быть пустым")
        if not self.stop.strip():
            raise RequestInvalidError(message="название остановки не может быть пустым")
        if (
            self.arrival_at is not None
            and self.departure_at is not None
            and self.arrival_at > self.departure_at
        ):
            raise RequestInvalidError(message="время прибытия на остановку не может быть позже отправления")
        return self


class TripPriceDefinitionDTO(TripModel):
    """One cell of the full origin-destination price matrix."""

    from_position: int = Field(ge=0, description="Origin stop position")
    to_position: int = Field(ge=1, description="Destination stop position")
    amount: Decimal = Field(
        ge=Decimal(0),
        max_digits=PRICE_MAX_DIGITS,
        decimal_places=PRICE_DECIMAL_PLACES,
        description=f"Per-seat price in {DEFAULT_CURRENCY}",
    )


class TripDraftDTO(TripModel):
    """A trip the dispatcher is still filling in: everything checked except who runs it.

    Exists as its own type because a draft is built from a route, and a route may name no
    vehicle and no driver — it is a schedule template, and whether it should carry them at
    all is still an open question. The draft therefore allows both to be empty, while
    `TripDefinitionDTO` below does not: the run itself always has a bus and a person.
    """

    stops: tuple[TripStopDefinitionDTO, ...] = Field(
        min_length=TRIP_MIN_STOPS,
        max_length=TRIP_MAX_STOPS,
        description="Ordered trip stops",
    )
    prices: tuple[TripPriceDefinitionDTO, ...] = Field(description="Complete OD price matrix")
    total_seats: int = Field(ge=1, le=SEATS_MAX_COUNT, description="Sellable vehicle capacity")
    vehicle_id: UUID | None = Field(
        default=None,
        description="Vehicle the draft starts from, empty when the route names none",
    )
    driver_id: UUID | None = Field(
        default=None,
        description="Driver the draft starts from, empty when the route names none",
    )

    @model_validator(mode="after")
    def validate_linear_trip(self) -> Self:
        """Validate schedule order and require every sellable OD price exactly once.

        Split the same way as `RouteDefinitionDTO`, which checks the identical shape on
        `(day_offset, time)` rather than on moments — the two must not drift apart.
        """
        self._validate_stop_identity()
        self._validate_schedule()
        self._validate_endpoint_roles()
        self._validate_price_matrix()
        return self

    def _validate_stop_identity(self) -> None:
        """Require every stop to be named and to appear at most once.

        Folded the way the dictionary folds, not merely lowercased: «Орёл» and «Орел» are one
        entry there, so a run naming both would carry the same stop twice under one label.
        """
        normalized_stop_keys = [
            f"{normalize_name(stop.city)}::{normalize_name(stop.stop)}" for stop in self.stops
        ]
        if any(not stop_key for stop_key in normalized_stop_keys):
            raise RequestInvalidError(message="название остановки не может быть пустым")
        if len(set(normalized_stop_keys)) != len(normalized_stop_keys):
            raise RequestInvalidError(message="остановки рейса не должны повторяться")

    def _validate_schedule(self) -> None:
        """Require endpoint time rules and a timeline that only moves forward."""
        first = self.stops[0]
        last = self.stops[-1]
        if first.arrival_at is not None or first.departure_at is None:
            raise RequestInvalidError(message="у первой остановки задаётся только время отправления")
        if last.arrival_at is None or last.departure_at is not None:
            raise RequestInvalidError(message="у последней остановки задаётся только время прибытия")
        if any(stop.arrival_at is None or stop.departure_at is None for stop in self.stops[1:-1]):
            raise RequestInvalidError(
                message="у промежуточной остановки обязательны время прибытия и отправления"
            )

        for previous, current in zip(self.stops, self.stops[1:], strict=False):
            if (
                previous.departure_at is not None
                and current.arrival_at is not None
                and previous.departure_at > current.arrival_at
            ):
                raise RequestInvalidError(
                    message="время следующей остановки должно быть не раньше отправления с предыдущей"
                )

    def _validate_endpoint_roles(self) -> None:
        """Require the run to be boardable where it starts and alightable where it ends.

        Only these two flags are ever read at an endpoint — position 0 can never be a
        destination and the last stop can never be an origin — and a trip that forbids
        boarding at its own origin silently disappears from the public feed, which offers
        every trip from its first stop.
        """
        if not self.stops[0].pickup_allowed:
            raise RequestInvalidError(message="на первой остановке рейса должна быть разрешена посадка")
        if not self.stops[-1].dropoff_allowed:
            raise RequestInvalidError(message="на последней остановке рейса должна быть разрешена высадка")

    def _validate_price_matrix(self) -> None:
        """Require every sellable stop pair to be priced exactly once.

        Sellable rather than merely forward: a pair ending where nobody may alight, or
        starting where nobody may board, can never be bought, so a price on it is a number
        the dispatcher was made to invent and that nothing will ever charge.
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


class TripDefinitionDTO(TripDraftDTO):
    """Complete content of one trip: a run always has a bus and a person driving it.

    Both are required here and nowhere else in the chain. A run with no vehicle sells seats
    nobody can count and leaves the passenger with no bus to look for; a run with no driver
    leaves them with nobody to call when it does not arrive. Seats stay a number of their
    own — a bus with one broken seat still runs, and the dispatcher corrects the count
    without touching the assignment.
    """

    vehicle_id: UUID = Field(
        description=(
            "Vehicle from the registry that runs this trip. Picking it seeds `total_seats`, "
            "but capacity stays this trip's own number"
        ),
    )
    driver_id: UUID = Field(
        description=(
            "Driver from the registry who runs this trip. Their name and phone are read "
            "through this link every time, never copied onto the trip"
        ),
    )


class TripCreateCommandDTO(TripModel):
    """Validated trip creation input."""

    definition: TripDefinitionDTO = Field(description="Complete content of the new trip")
    route_id: UUID | None = Field(
        default=None,
        description=(
            "Route this trip was generated from. A live link, not a label: re-applying "
            "the route finds its trips through it, and a route that has any is refused deletion"
        ),
    )


class TripUpdateCommandDTO(TripModel):
    """Whole-content trip replacement guarded by optimistic concurrency."""

    expected_version: int = Field(ge=1, description="Current trip version required for the update")
    definition: TripDefinitionDTO = Field(description="Complete replacement content of the trip")


class TripStopResultDTO(TripModel):
    """One persisted stop returned by the API."""

    trip_stop_id: UUID
    position: int
    name: str
    city: str
    stop: str
    arrival_at: datetime | None
    departure_at: datetime | None
    pickup_allowed: bool
    dropoff_allowed: bool


class TripPriceResultDTO(TripModel):
    """One persisted OD price returned to the dispatcher."""

    trip_price_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    from_position: int
    to_position: int
    amount: Decimal


class TripSegmentResultDTO(TripModel):
    """Derived occupancy for one adjacent trip segment."""

    trip_segment_id: UUID
    position: int
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    booked_seats: int
    free_seats: int


class TripIntervalResultDTO(TripModel):
    """Passenger-facing price and availability for one bookable OD pair."""

    from_stop_id: UUID
    to_stop_id: UUID
    from_position: int
    to_position: int
    price: Decimal
    free_seats: int


class TripResultDTO(TripModel):
    """One trip aggregate with segment-level occupancy for the dispatcher."""

    trip_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    total_seats: int
    booked_seats: int
    free_seats: int
    sold_seats: int
    status: TripStatus
    version: int
    price_revision: int
    stops: tuple[TripStopResultDTO, ...]
    prices: tuple[TripPriceResultDTO, ...]
    segments: tuple[TripSegmentResultDTO, ...]
    created_at: datetime
    updated_at: datetime
    route_id: UUID | None = Field(default=None, description="Route template this trip was generated from")
    route_name: str | None = Field(default=None, description="Name of that route, absent once it is deleted")
    vehicle: VehiclePublicDTO | None = Field(
        default=None, description="Bus running this trip; every run has one"
    )
    driver: DriverPublicDTO | None = Field(
        default=None, description="Person driving this trip; every run has one"
    )


class TripPublicDTO(TripModel):
    """One bookable origin-destination offer shown to passengers."""

    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    currency: str
    free_seats: int
    price_revision: int
    intermediate_stops: int
    stops: tuple[TripStopResultDTO, ...]
    origin_options: tuple[TripIntervalResultDTO, ...]
    destination_options: tuple[TripIntervalResultDTO, ...]
    vehicle: VehiclePublicDTO | None = Field(
        default=None,
        description="Bus meeting the passenger, by make and plate; every run has one",
    )
    driver: DriverPublicDTO | None = Field(
        default=None,
        description="Person meeting the passenger, by name and mobile; every run has one",
    )


class TripListItemDTO(TripModel):
    """Lean trip offer used by cards in the public listing."""

    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    currency: str
    free_seats: int
    intermediate_stops: int
    vehicle: VehiclePublicDTO | None = Field(
        default=None, description="Bus running this trip; every run has one"
    )


class TripListResultDTO(TripModel):
    """A page of available trip offers for the passenger listing."""

    items: tuple[TripListItemDTO, ...]
    has_more: bool
    next_cursor: str | None


class TripStopSuggestionListDTO(TripModel):
    """Autocomplete suggestions for stop names."""

    items: tuple[str, ...]


class TripCitySuggestionDTO(TripModel):
    """One city to search by, with the stop that matched when the city name itself did not."""

    city: str
    stop: str | None = None


class TripCitySuggestionListDTO(TripModel):
    """Autocomplete suggestions for city names."""

    items: tuple[TripCitySuggestionDTO, ...]


class AdminTripListSegmentDTO(TripModel):
    """Minimal adjacent-segment occupancy used by the dispatcher list."""

    trip_segment_id: UUID
    position: int
    origin: str
    destination: str
    booked_seats: int
    free_seats: int


class AdminTripListItemDTO(TripModel):
    """Lean dispatcher trip card without stops or the quadratic price matrix."""

    trip_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    price: Decimal
    total_seats: int
    booked_seats: int
    free_seats: int
    status: TripStatus
    segments: tuple[AdminTripListSegmentDTO, ...]
    route_id: UUID | None = Field(default=None, description="Route template this trip was generated from")
    route_name: str | None = Field(default=None, description="Name of that route, absent once it is deleted")
    vehicle: VehiclePublicDTO | None = Field(
        default=None, description="Bus running this trip; every run has one"
    )
    driver: DriverPublicDTO | None = Field(
        default=None,
        description=(
            "Who runs this trip; every run has one. Name and phone only — the listing has no "
            "room for a portrait and nobody reads years of experience off a table row"
        ),
    )


class AdminTripListResultDTO(TripModel):
    """Paginated dispatcher trip listing."""

    items: tuple[AdminTripListItemDTO, ...]
    total: int
    limit: int
    offset: int


class TripSnapshotDTO(TripModel):
    """Typed trip aggregate snapshot dumped to JSON for the audit log."""

    stops: tuple[TripStopDefinitionDTO, ...]
    prices: tuple[TripPriceDefinitionDTO, ...]
    total_seats: int
    status: TripStatus
    version: int
    price_revision: int
    vehicle_id: UUID | None = None
    driver_id: UUID | None = None
