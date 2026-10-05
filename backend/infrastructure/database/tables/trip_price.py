"""Full origin-destination price matrix for trips."""

from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    UniqueConstraint,
    Uuid,
)
from sqlmodel import Column, Field

from backend.application.types.constants import PRICE_DECIMAL_PLACES, PRICE_MAX_DIGITS
from backend.infrastructure.database.base import BaseModel


class TripPrice(BaseModel, table=True):
    """The per-seat price for one ordered pair of stops in a trip."""

    __tablename__ = "trip_price"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("from_position < to_position", name="ck_trip_prices_forward_only"),
        CheckConstraint("amount >= 0", name="ck_trip_prices_amount_non_negative"),
        UniqueConstraint("trip_id", "from_stop_id", "to_stop_id", name="uq_trip_prices_stop_pair"),
        UniqueConstraint("trip_id", "from_position", "to_position", name="uq_trip_prices_position_pair"),
        ForeignKeyConstraint(
            ["trip_id", "from_position", "from_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="CASCADE",
            name="fk_trip_prices_from_stop",
        ),
        ForeignKeyConstraint(
            ["trip_id", "to_position", "to_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="CASCADE",
            name="fk_trip_prices_to_stop",
        ),
    )

    trip_price_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    trip_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("trip.trip_id", ondelete="CASCADE"),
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
    amount: Decimal = Field(
        sa_column=Column(Numeric(precision=PRICE_MAX_DIGITS, scale=PRICE_DECIMAL_PLACES), nullable=False),
    )
