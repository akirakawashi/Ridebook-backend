"""Database table for passenger bookings."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    text,
)
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import (
    DEFAULT_CURRENCY,
    IDEMPOTENCY_KEY_MAX_LENGTH,
    PRICE_DECIMAL_PLACES,
    PRICE_MAX_DIGITS,
    SEATS_MAX_COUNT,
    STOP_LABEL_MAX_LENGTH,
)
from backend.application.types.enums import BookingStatus, PaymentStatus
from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.columns import enum_column_values
from backend.infrastructure.database.types.constants import (
    AMOUNT_MAX_DIGITS,
    CURRENCY_MAX_LENGTH,
    ENUM_MAX_LENGTH,
    PAYMENT_REFERENCE_MAX_LENGTH,
    REQUEST_FINGERPRINT_LENGTH,
)


class Booking(BaseModel, table=True):
    """One passenger booking over a half-open stop interval.

    A booking holds its seats on every segment in ``[from_position, to_position)`` from the
    moment it is created until somebody cancels it. There is no deadline: the phone that made
    it has already answered a code, so there is nothing left to prove and nothing to wait for.
    ``payment_status`` answers the separate question of whether the seat has been paid for.
    """

    __tablename__ = "booking"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("seats_count > 0", name="ck_bookings_seats_count_positive"),
        CheckConstraint(
            f"seats_count <= {SEATS_MAX_COUNT}",
            name="ck_bookings_seats_count_bounded",
        ),
        CheckConstraint("from_position < to_position", name="ck_bookings_forward_interval"),
        CheckConstraint("unit_price >= 0", name="ck_bookings_unit_price_non_negative"),
        CheckConstraint("total_amount >= 0", name="ck_bookings_total_amount_non_negative"),
        CheckConstraint(
            "total_amount = unit_price * seats_count",
            name="ck_bookings_total_matches_unit_price",
        ),
        CheckConstraint("price_revision > 0", name="ck_bookings_price_revision_positive"),
        ForeignKeyConstraint(
            ["trip_id", "from_position", "from_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="RESTRICT",
            name="fk_bookings_from_stop",
        ),
        ForeignKeyConstraint(
            ["trip_id", "to_position", "to_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="RESTRICT",
            name="fk_bookings_to_stop",
        ),
        # Seats are counted per segment: the bookings of one trip whose interval covers a
        # position. The interval columns make that a range read rather than a filter, and
        # the leading `trip_id` also serves every plain "bookings of this trip" lookup.
        Index("ix_bookings_trip_interval", "trip_id", "from_position", "to_position"),
        # The passenger's own page asks by departure, not by purchase: the trip leaving next
        # is the one they came to look at, whichever order the bookings were bought in.
        Index("ix_bookings_customer_departure", "customer_id", "departure_at"),
        Index("ix_bookings_created_id", text("created_at DESC"), "booking_id"),
        Index("ix_bookings_status_created_id", "status", text("created_at DESC"), "booking_id"),
        Index(
            "ix_bookings_payment_created_id",
            "payment_status",
            text("created_at DESC"),
            "booking_id",
        ),
        Index("ix_bookings_departure_at", "departure_at"),
        Index(
            "ix_bookings_origin_name_trgm",
            "origin_name",
            postgresql_using="gin",
            postgresql_ops={"origin_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_bookings_destination_name_trgm",
            "destination_name",
            postgresql_using="gin",
            postgresql_ops={"destination_name": "gin_trgm_ops"},
        ),
        Index("uq_bookings_idempotency_key", "idempotency_key", unique=True),
    )

    booking_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    trip_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("trip.trip_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    from_stop_id: UUID = Field(
        sa_column=Column(Uuid(as_uuid=True), nullable=False),
    )
    to_stop_id: UUID = Field(
        sa_column=Column(Uuid(as_uuid=True), nullable=False),
    )
    from_position: int = Field(sa_column=Column(Integer(), nullable=False))
    to_position: int = Field(sa_column=Column(Integer(), nullable=False))
    origin_name: str = Field(sa_column=Column(String(length=STOP_LABEL_MAX_LENGTH), nullable=False))
    destination_name: str = Field(sa_column=Column(String(length=STOP_LABEL_MAX_LENGTH), nullable=False))
    departure_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    arrival_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    customer_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("customer.customer_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    seats_count: int = Field(sa_column=Column(Integer(), nullable=False))
    unit_price: Decimal = Field(
        sa_column=Column(Numeric(precision=PRICE_MAX_DIGITS, scale=PRICE_DECIMAL_PLACES), nullable=False),
    )
    total_amount: Decimal = Field(
        sa_column=Column(Numeric(precision=AMOUNT_MAX_DIGITS, scale=PRICE_DECIMAL_PLACES), nullable=False),
    )
    currency: str = Field(
        default=DEFAULT_CURRENCY,
        sa_column=Column(String(length=CURRENCY_MAX_LENGTH), nullable=False),
    )
    price_revision: int = Field(sa_column=Column(Integer(), nullable=False))
    idempotency_key: str = Field(
        sa_column=Column(String(length=IDEMPOTENCY_KEY_MAX_LENGTH), nullable=False),
    )
    request_fingerprint: str = Field(
        sa_column=Column(String(length=REQUEST_FINGERPRINT_LENGTH), nullable=False),
    )
    status: BookingStatus = Field(
        default=BookingStatus.CONFIRMED,
        sa_column=Column(
            Enum(
                BookingStatus, native_enum=False, length=ENUM_MAX_LENGTH, values_callable=enum_column_values
            ),
            nullable=False,
        ),
    )
    payment_status: PaymentStatus = Field(
        default=PaymentStatus.PENDING,
        sa_column=Column(
            Enum(
                PaymentStatus, native_enum=False, length=ENUM_MAX_LENGTH, values_callable=enum_column_values
            ),
            nullable=False,
        ),
    )
    payment_reference: str | None = Field(
        default=None,
        sa_column=Column(String(length=PAYMENT_REFERENCE_MAX_LENGTH), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    paid_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    cancelled_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
