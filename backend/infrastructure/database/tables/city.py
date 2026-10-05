"""Dictionary of settlement names used by trip stops."""

from uuid import UUID, uuid4

from sqlalchemy import Index, String, Uuid
from sqlmodel import Column, Field

from backend.application.types.constants import POINT_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel


class City(BaseModel, table=True):
    """One city used by one or more stops.

    ``name_key`` is the comparison form of ``name`` (see `application.types.naming`) and
    carries the uniqueness constraint, so «Щёлкино» and «щелкино» are one entry rather than
    two. Storing it beats computing it in an index: every search then reads a plain column,
    and the rule stays a product decision instead of a SQL expression frozen into the schema.
    """

    __tablename__ = "city"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        Index("uq_cities_name_key", "name_key", unique=True),
        Index(
            "ix_cities_name_key_trgm",
            "name_key",
            postgresql_using="gin",
            postgresql_ops={"name_key": "gin_trgm_ops"},
        ),
    )

    city_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    name: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
    name_key: str = Field(sa_column=Column(String(length=POINT_MAX_LENGTH), nullable=False))
