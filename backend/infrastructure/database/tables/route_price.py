"""Full origin-destination price matrix of a route."""

from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Numeric, UniqueConstraint, Uuid
from sqlmodel import Column, Field

from backend.application.types.constants import PRICE_DECIMAL_PLACES, PRICE_MAX_DIGITS
from backend.infrastructure.database.base import BaseModel


class RoutePrice(BaseModel, table=True):
    """The per-seat price for one ordered pair of route stops.

    The matrix covers every stop the route can serve. A trip that skips some of them
    reads its own prices straight out of this matrix, so dropping a stop never means
    re-entering fares.
    """

    __tablename__ = "route_price"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        CheckConstraint("from_position < to_position", name="ck_route_prices_forward_only"),
        CheckConstraint("amount >= 0", name="ck_route_prices_amount_non_negative"),
        UniqueConstraint("route_id", "from_position", "to_position", name="uq_route_prices_position_pair"),
    )

    route_price_id: UUID = Field(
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
    from_position: int = Field(sa_column=Column(Integer(), nullable=False))
    to_position: int = Field(sa_column=Column(Integer(), nullable=False))
    amount: Decimal = Field(
        sa_column=Column(Numeric(precision=PRICE_MAX_DIGITS, scale=PRICE_DECIMAL_PLACES), nullable=False),
    )
