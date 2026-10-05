"""Registry of the vehicles a carrier runs its trips with."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Index, Integer, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import (
    CONTENT_TEXT_MAX_LENGTH,
    PLATE_MAX_LENGTH,
    POINT_MAX_LENGTH,
    SEATS_MAX_COUNT,
)
from backend.infrastructure.database.base import BaseModel


class Vehicle(BaseModel, table=True):
    """One bus a trip can be run with, and a card the site can show.

    Capacity lives here as the number to offer when a trip picks this vehicle, not as the
    number the trip sells by: a trip keeps its own `total_seats`, so re-measuring a bus
    later can never shrink a run that already has bookings.

    ``plate_key`` is the comparison form of ``plate`` (see `vehicles.plates`) and carries the
    uniqueness constraint, so the same bus cannot be entered twice under Latin and Cyrillic
    spellings of the same number. ``name_key`` is the same idea for the make, folding «ё» and
    case so the list sorts and searches by one spelling.

    ``photos`` is an ordered JSONB array rather than a child table: the order is the order
    the site pages through, the list is short and bounded, and it is only ever read and
    written whole with the vehicle it belongs to.
    """

    __tablename__ = "vehicle"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("seats > 0", name="ck_vehicles_seats_positive"),
        CheckConstraint(f"seats <= {SEATS_MAX_COUNT}", name="ck_vehicles_seats_bounded"),
        Index("uq_vehicles_plate_key", "plate_key", unique=True),
        # Same shape as the route list: live vehicles first, then by name.
        Index("ix_vehicles_archived_name_key", "is_archived", "name_key"),
    )

    vehicle_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    name: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    name_key: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    description: str = Field(
        default="", sa_column=Column(String(length=CONTENT_TEXT_MAX_LENGTH), nullable=False)
    )
    plate: str = Field(sa_column=Column(String(length=PLATE_MAX_LENGTH), nullable=False))
    plate_key: str = Field(sa_column=Column(String(length=PLATE_MAX_LENGTH), nullable=False))
    seats: int = Field(sa_column=Column(Integer(), nullable=False))
    photos: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    is_public: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False))
    is_archived: bool = Field(default=False, sa_column=Column(Boolean(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        ),
    )
