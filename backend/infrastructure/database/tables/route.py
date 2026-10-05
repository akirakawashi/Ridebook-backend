"""Reusable trip templates: one named schedule a carrier repeats on many dates."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Uuid
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import POINT_MAX_LENGTH, SEATS_MAX_COUNT
from backend.infrastructure.database.base import BaseModel


class Route(BaseModel, table=True):
    """One repeating schedule a dispatcher generates trips from.

    A seasonal route is archived rather than deleted: deleting it would cut the link every
    trip it produced still carries, and that link is what answers which schedule a run grew
    out of when something is disputed months later.

    A route holds times of day rather than moments in time, plus the full origin-destination
    price matrix over every stop it can serve. Generating a trip copies this content, so a
    later edit of the route never touches trips that already exist — bookings are attached
    to their own trip rows and their price is frozen at purchase.

    ``name_key`` is the comparison form of ``name``, so two routes cannot differ by «ё»
    alone. ``vehicle_id`` is the bus this schedule is normally run with — a default for generated
    trips, so a month of runs does not mean picking the same machine thirty times, and
    ``driver_id`` is the same default for the person behind the wheel.
    """

    __tablename__ = "route"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("total_seats > 0", name="ck_routes_total_seats_positive"),
        CheckConstraint(
            f"total_seats <= {SEATS_MAX_COUNT}",
            name="ck_routes_total_seats_bounded",
        ),
        Index("uq_routes_name_key", "name_key", unique=True),
        # The working list is "live routes, by name" — one index over the pair, in the same
        # order the query sorts them.
        Index("ix_routes_archived_name_key", "is_archived", "name_key"),
    )

    route_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    name: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    name_key: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    vehicle_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("vehicle.vehicle_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    driver_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("driver.driver_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    total_seats: int = Field(sa_column=Column(Integer(), nullable=False))
    is_archived: bool = Field(default=False, sa_column=Column(Boolean(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        ),
    )
