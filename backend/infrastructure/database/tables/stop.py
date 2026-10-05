"""Dictionary of named boarding points within cities."""

from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, Index, String, Uuid
from sqlmodel import Column, Field

from backend.application.types.constants import POINT_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel


class Stop(BaseModel, table=True):
    """One named stop that belongs to a city.

    ``name_key`` is the comparison form of ``name``; uniqueness is per city, because
    «Симферополь (Ашан)» and «Севастополь (Ашан)» are two different places.
    """

    __tablename__ = "stop"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        Index("uq_stops_city_name_key", "city_id", "name_key", unique=True),
        Index(
            "ix_stops_name_key_trgm",
            "name_key",
            postgresql_using="gin",
            postgresql_ops={"name_key": "gin_trgm_ops"},
        ),
    )

    stop_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    city_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("city.city_id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    name: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    name_key: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
