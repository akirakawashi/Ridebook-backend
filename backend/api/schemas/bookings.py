"""Booking request schemas."""

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from backend.application.customers import CustomerNameDTO
from backend.application.errors import RequestInvalidError
from backend.application.types.constants import PRICE_DECIMAL_PLACES, PRICE_MAX_DIGITS, SEATS_MAX_COUNT


class BookingCreateRequestDTO(BaseModel):
    """Create a booking over one stop interval, held from this moment until cancelled.

    Who the booking belongs to is said exactly once: either by a confirmed phone in the body,
    or by a session in the ``Authorization`` header. A signed-in passenger sends neither of the
    two fields below — their account already carries both the number and the name.
    """

    trip_id: UUID = Field(description="Trip to book")
    from_stop_id: UUID = Field(description="Boarding stop within the trip")
    to_stop_id: UUID = Field(description="Alighting stop within the trip")
    verification_id: UUID | None = Field(
        default=None,
        description=(
            "Proof that the passenger's phone answered its code, from /verification/codes/confirm. "
            "Omit when booking from a signed-in session"
        ),
    )
    customer: CustomerNameDTO | None = Field(
        default=None,
        description="Passenger's full name, sent alongside a verification_id when the number is new here",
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

    @model_validator(mode="after")
    def validate_identity_fields(self) -> "BookingCreateRequestDTO":
        """Refuse a proof without a name, and a name without a proof.

        The two are one statement — «this number is mine, and this is who I am» — so half of it
        is always a mistake: a name alone identifies nobody, and a proof alone cannot open an
        account for a number booking here for the first time.
        """
        if (self.verification_id is None) != (self.customer is None):
            raise RequestInvalidError(message="verification_id и customer передаются вместе")
        return self
