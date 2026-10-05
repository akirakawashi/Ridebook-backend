"""Database table for dispatcher-published trips."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, Integer, Uuid
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import SEATS_MAX_COUNT
from backend.application.types.enums import TripStatus
from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.columns import enum_column_values
from backend.infrastructure.database.types.constants import ENUM_MAX_LENGTH


class Trip(BaseModel, table=True):
    """One scheduled vehicle run with an ordered stop sequence.

    Stops, adjacent segments, and the full origin-destination price matrix live
    in child tables. Free/booked seats are derived per segment from active
    bookings and are never stored on this row.

    ``vehicle_id`` names the bus that runs it, and only that: capacity stays in
    ``total_seats``, seeded from the vehicle at the moment it is picked. Re-measuring a bus
    in the registry must never shrink a run that has already been sold.

    ``driver_id`` names the person driving it. Nothing about them is copied here — not the
    name, and least of all the phone: the passenger is given the number of whoever is
    assigned right now, so reassigning the run has to change it by itself.

    Both are mandatory, unlike on ``route``: a template may leave them open, a run may not.
    Their ``RESTRICT`` follows from that — a bus or a person that some run still points at
    cannot be deleted out from under it, and retiring them is the supported way out.
    """

    __tablename__ = "trip"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("total_seats > 0", name="ck_trips_total_seats_positive"),
        CheckConstraint(
            f"total_seats <= {SEATS_MAX_COUNT}",
            name="ck_trips_total_seats_bounded",
        ),
        CheckConstraint("version > 0", name="ck_trips_version_positive"),
        CheckConstraint("price_revision > 0", name="ck_trips_price_revision_positive"),
        Index("ix_trips_route_id", "route_id"),
        # Both are read by one question asked on every trip saved: is this bus or this
        # person already out on another run over the same hours. It arrives as
        # `vehicle_id = ? OR driver_id = ?`, which the planner answers by combining the two.
        Index("ix_trips_vehicle_id", "vehicle_id"),
        Index("ix_trips_driver_id", "driver_id"),
    )

    trip_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    route_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("route.route_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    vehicle_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("vehicle.vehicle_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    driver_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("driver.driver_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    total_seats: int = Field(sa_column=Column(Integer(), nullable=False))
    status: TripStatus = Field(
        default=TripStatus.SCHEDULED,
        sa_column=Column(
            Enum(TripStatus, native_enum=False, length=ENUM_MAX_LENGTH, values_callable=enum_column_values),
            nullable=False,
        ),
    )
    version: int = Field(default=1, sa_column=Column(Integer(), nullable=False))
    price_revision: int = Field(default=1, sa_column=Column(Integer(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        ),
    )
