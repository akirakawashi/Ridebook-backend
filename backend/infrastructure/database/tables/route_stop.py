"""Ordered stop calls of a route, expressed as times of day."""

from datetime import time
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    UniqueConstraint,
    Uuid,
)
from sqlmodel import Column, Field

from backend.application.types.constants import STOP_LABEL_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel


class RouteStop(BaseModel, table=True):
    """One stop of a route at a time of day, possibly on a later calendar day.

    ``day_offset`` counts whole days from the departure date of the first stop, so a run
    that leaves at 23:40 and arrives at 06:10 the next morning is expressed exactly.

    One offset covers both times of a stop, so a dwell that itself crosses midnight
    (arrive 23:50, leave 00:10) cannot be expressed and is rejected by the time-order
    check. Trips generated from the route can still be edited into that shape by hand.
    """

    __tablename__ = "route_stop"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_route_stops_position_non_negative"),
        CheckConstraint("day_offset >= 0", name="ck_route_stops_day_offset_non_negative"),
        CheckConstraint(
            "arrival_time IS NOT NULL OR departure_time IS NOT NULL",
            name="ck_route_stops_has_schedule_time",
        ),
        CheckConstraint("arrival_time <= departure_time", name="ck_route_stops_time_order"),
        # Almost every read of route stops is "the stops of this route, in order", and this
        # unique constraint is a btree over exactly those two columns. Unlike `trip_stops`,
        # nothing points at a route stop by a composite key, so there is no second, wider
        # constraint to carry.
        UniqueConstraint("route_id", "position", name="uq_route_stops_route_position"),
        # The exception, and the reason these two exist: the dictionary asks the opposite
        # question — what stands on this city or this stop — to say which entries can be
        # renamed away or deleted. Without them every city on the page costs a full scan
        # of this table, and `trip_stops` carries the same pair for the same reason.
        Index("ix_route_stops_city_id", "city_id"),
        Index("ix_route_stops_stop_id", "stop_id"),
    )

    route_stop_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    route_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("route.route_id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    position: int = Field(sa_column=Column(Integer(), nullable=False))
    city_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("city.city_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    stop_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("stop.stop_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    name: str = Field(sa_column=Column(String(length=STOP_LABEL_MAX_LENGTH), nullable=False))
    arrival_time: time | None = Field(default=None, sa_column=Column(Time(), nullable=True))
    departure_time: time | None = Field(default=None, sa_column=Column(Time(), nullable=True))
    day_offset: int = Field(default=0, sa_column=Column(Integer(), nullable=False))
    pickup_allowed: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False))
    dropoff_allowed: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False))
