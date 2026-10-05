"""Adjacent physical segments of linear trips."""

from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Integer, UniqueConstraint, Uuid
from sqlmodel import Column, Field

from backend.infrastructure.database.base import BaseModel


class TripSegment(BaseModel, table=True):
    """One adjacent segment connecting stop ``position`` to ``position + 1``."""

    __tablename__ = "trip_segment"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_trip_segments_position_non_negative"),
        CheckConstraint("to_position = position + 1", name="ck_trip_segments_adjacent_positions"),
        UniqueConstraint("trip_id", "position", name="uq_trip_segments_trip_position"),
        UniqueConstraint("trip_id", "from_stop_id", "to_stop_id", name="uq_trip_segments_stop_pair"),
        ForeignKeyConstraint(
            ["trip_id", "position", "from_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="CASCADE",
            name="fk_trip_segments_from_stop",
        ),
        ForeignKeyConstraint(
            ["trip_id", "to_position", "to_stop_id"],
            ["trip_stop.trip_id", "trip_stop.position", "trip_stop.trip_stop_id"],
            ondelete="CASCADE",
            name="fk_trip_segments_to_stop",
        ),
    )

    trip_segment_id: UUID = Field(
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
    to_position: int = Field(sa_column=Column(Integer(), nullable=False))
    from_stop_id: UUID = Field(
        sa_column=Column(Uuid(as_uuid=True), nullable=False),
    )
    to_stop_id: UUID = Field(
        sa_column=Column(Uuid(as_uuid=True), nullable=False),
    )
