"""Typed commands and results for segment bookings."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.application.customers.models import CustomerNameDTO
from backend.application.drivers.models import DriverPublicDTO
from backend.application.trips.models import TripStopResultDTO
from backend.application.types.constants import (
    IDEMPOTENCY_KEY_MAX_LENGTH,
    IDEMPOTENCY_KEY_MIN_LENGTH,
    PRICE_DECIMAL_PLACES,
    PRICE_MAX_DIGITS,
    SEATS_MAX_COUNT,
)
from backend.application.types.enums import BookingStatus, PaymentStatus
from backend.application.vehicles.models import VehiclePublicDTO


class BookingModel(BaseModel):
    """Strict immutable base for booking application contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class BookingCreateCommandDTO(BookingModel):
    """Passenger request to book one segment interval.

    Carries both ways of naming the buyer so that the use case, not the endpoint, decides which
    one applies — including refusing the request that arrives with both or with neither.
    """

    trip_id: UUID = Field(description="Trip to book")
    from_stop_id: UUID = Field(description="Boarding stop within the trip")
    to_stop_id: UUID = Field(description="Alighting stop within the trip")
    customer_id: UUID | None = Field(
        default=None,
        description="Account behind the session this request carried, if it carried one",
    )
    verification_id: UUID | None = Field(
        default=None,
        description="Proof that the phone answered its code; spent here and never usable twice",
    )
    customer: CustomerNameDTO | None = Field(
        default=None,
        description="Full name to open an account with, if this number has none yet",
    )
    seats_count: int = Field(ge=1, le=SEATS_MAX_COUNT, description="Number of seats to book")
    expected_unit_price: Decimal = Field(
        ge=Decimal(0),
        max_digits=PRICE_MAX_DIGITS,
        decimal_places=PRICE_DECIMAL_PLACES,
        description="Seat price the passenger was shown; must still match the trip's current price",
    )
    expected_price_revision: int = Field(
        ge=1,
        description="Trip price revision the passenger was shown; checkout fails if prices changed since",
    )
    idempotency_key: str = Field(
        min_length=IDEMPOTENCY_KEY_MIN_LENGTH,
        max_length=IDEMPOTENCY_KEY_MAX_LENGTH,
        description="Client-generated key for safe request retries",
    )


class BookingSummaryDTO(BookingModel):
    """Short immutable booking view returned on creation."""

    booking_id: UUID
    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    seats_count: int
    unit_price: Decimal
    total_amount: Decimal
    currency: str
    status: BookingStatus
    payment_status: PaymentStatus
    created_at: datetime


class BookingResultDTO(BookingModel):
    """Full immutable booking view for the dispatcher."""

    booking_id: UUID
    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    customer_id: UUID
    customer_name: str
    customer_phone: str
    seats_count: int
    unit_price: Decimal
    total_amount: Decimal
    currency: str
    price_revision: int
    status: BookingStatus
    payment_status: PaymentStatus
    created_at: datetime
    paid_at: datetime | None
    cancelled_at: datetime | None


class AdminBookingTripDTO(BookingModel):
    """Route context attached to a booking in the global dispatcher listing."""

    trip_id: UUID
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    stops: tuple[TripStopResultDTO, ...]


class AdminBookingItemDTO(BookingResultDTO):
    """One booking enriched with enough trip context for the dispatcher UI."""

    trip: AdminBookingTripDTO


class AdminBookingListResultDTO(BookingModel):
    """Paginated global booking listing for the dispatcher."""

    items: tuple[AdminBookingItemDTO, ...]
    total: int
    limit: int
    offset: int


class CustomerBookingItemDTO(BookingResultDTO):
    """One of a passenger's own bookings, with who and what will come for them.

    The crew rides with the booking rather than being fetched from the trip, because the trip
    offer is only served while it is still on sale: it stops answering the moment the bus
    leaves, and that is exactly when the passenger is holding the phone at the roadside.

    Read at every request, never copied onto the booking: reassign the run to another bus or
    another driver, and the passenger sees who is actually coming, with nothing to update.
    """

    vehicle: VehiclePublicDTO | None
    driver: DriverPublicDTO | None


class CustomerBookingListResultDTO(BookingModel):
    """One page of the bookings a passenger made, for their own page."""

    items: tuple[CustomerBookingItemDTO, ...]
    total: int
    limit: int
    offset: int


class BookingSnapshotDTO(BookingModel):
    """Typed snapshot of a booking's stored fields, dumped to JSON for the audit log."""

    trip_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    origin: str
    destination: str
    customer_name: str
    customer_phone: str
    seats_count: int
    unit_price: Decimal
    total_amount: Decimal
    currency: str
    price_revision: int
    status: BookingStatus
    payment_status: PaymentStatus
    payment_reference: str | None
