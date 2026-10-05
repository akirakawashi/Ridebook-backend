"""Which stop pairs can actually be sold, shared by trips and routes.

A stop that only picks up can never end a ride, and a stop that only drops off can never
start one. Pairs reaching either of them are not fares — they are cells nobody is able to
buy, and requiring them made the dispatcher invent a price for a technical stop in both
directions before the form would submit.

Structural on purpose, the same way `SeatInterval` is in `inventory.py`: both
`TripStopDefinitionDTO` and `RouteStopDefinitionDTO` satisfy `ServicedStop` without importing
it, so one rule covers both without either models module depending on the other.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol


class PricedPair(Protocol):
    """One priced pair of positions, however it is currently held.

    Structural for the same reason as `ServicedStop`: a stored `TripPrice` row and a
    requested `TripPriceDefinitionDTO` describe the same fare, and comparing what was asked
    for against what is stored must not mean writing that comparison twice.
    """

    @property
    def from_position(self) -> int:
        """Position a passenger boards at."""

    @property
    def to_position(self) -> int:
        """Position a passenger alights at."""

    @property
    def amount(self) -> Decimal:
        """Per-seat price of the pair."""


def price_signature(prices: Sequence[PricedPair]) -> tuple[tuple[int, int, Decimal], ...]:
    """Reduce a fare matrix to something two versions of it can be compared by.

    Sorted, because the matrix is a set of cells rather than a list: the same fares read back
    in a different order are the same prices, and calling that an edit would bump the price
    revision and refuse every checkout already in flight.
    """
    return tuple(sorted((price.from_position, price.to_position, price.amount) for price in prices))


class ServicedStop(Protocol):
    """Anything that states what a vehicle does for passengers at one stop.

    Read-only properties rather than plain attributes: every implementer is immutable —
    the two frozen pydantic definitions and the generated-roles tuple alike — and a
    mutable attribute in the protocol would turn all of them down.
    """

    @property
    def pickup_allowed(self) -> bool:
        """Whether passengers may board here."""

    @property
    def dropoff_allowed(self) -> bool:
        """Whether passengers may alight here."""


def sellable_pairs(stops: Sequence[ServicedStop]) -> set[tuple[int, int]]:
    """Return every forward pair of positions a passenger could actually travel.

    Never empty for a valid trip or route: both pin their endpoints to boardable-first and
    alightable-last, so `(0, len(stops) - 1)` always survives.
    """
    return {
        (origin, destination)
        for origin in range(len(stops) - 1)
        if stops[origin].pickup_allowed
        for destination in range(origin + 1, len(stops))
        if stops[destination].dropoff_allowed
    }
