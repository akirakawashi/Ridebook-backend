"""Ordered stop calls for scheduled trips."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid
from sqlmodel import Column, DateTime, Field

from backend.application.types.constants import STOP_LABEL_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel


class TripStop(BaseModel, table=True):
    """One arrival/departure point in a trip's linear stop sequence."""

    __tablename__ = "trip_stop"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_trip_stops_position_non_negative"),
        CheckConstraint(
            "arrival_at IS NOT NULL OR departure_at IS NOT NULL",
            name="ck_trip_stops_has_schedule_time",
        ),
        CheckConstraint("arrival_at <= departure_at", name="ck_trip_stops_time_order"),
        UniqueConstraint("trip_id", "position", name="uq_trip_stops_trip_position"),
        UniqueConstraint(
            "trip_id",
            "position",
            "trip_stop_id",
            name="uq_trip_stops_trip_position_id",
        ),
        Index("ix_trip_stops_city_id", "city_id"),
        Index("ix_trip_stops_stop_id", "stop_id"),
        # No index over `name` beyond the trigram one below: the public feed matches cities
        # through the dictionary now, and the only remaining search on this column is the
        # dispatcher's substring one, which a btree cannot serve anyway.
        Index("ix_trip_stops_position_departure", "position", "departure_at", "trip_id"),
        Index(
            "ix_trip_stops_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    trip_stop_id: UUID = Field(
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
    arrival_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    departure_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    pickup_allowed: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False))
    dropoff_allowed: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False))
