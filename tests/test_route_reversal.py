"""Reversing a route: pure arithmetic on a minute axis, no database and no HTTP.

A mistake in the day rollover is the most expensive kind this domain has — it does not
raise, it quietly puts a run on the wrong day. So the rule is checked directly, in numbers,
rather than through a trip that happens to come out right.
"""

from datetime import time
from decimal import Decimal

from backend.application.routes.reversal import (
    copied_stops,
    reversed_prices,
    reversed_stops,
)
from backend.infrastructure.database.repositories import RouteStopRowDTO
from backend.infrastructure.database.tables import RoutePrice, RouteStop


def _row(
    position: int,
    city: str,
    *,
    arrival: str | None,
    departure: str | None,
    day_offset: int = 0,
    pickup: bool = True,
    dropoff: bool = True,
) -> RouteStopRowDTO:
    return RouteStopRowDTO(
        stop=RouteStop(
            position=position,
            name=city,
            arrival_time=time.fromisoformat(arrival) if arrival else None,
            departure_time=time.fromisoformat(departure) if departure else None,
            day_offset=day_offset,
            pickup_allowed=pickup,
            dropoff_allowed=dropoff,
        ),
        city_name=city,
        stop_name=city,
    )


def _price(from_position: int, to_position: int, amount: str) -> RoutePrice:
    return RoutePrice(from_position=from_position, to_position=to_position, amount=Decimal(amount))


_DAY_ROUTE = (
    _row(0, "Симферополь", arrival=None, departure="08:00", dropoff=False),
    _row(1, "Алушта", arrival="09:00", departure="09:10"),
    _row(2, "Ялта", arrival="10:00", departure=None, pickup=False),
)


def test_copy_repeats_the_route_as_it_was() -> None:
    copy = copied_stops(_DAY_ROUTE)

    assert [stop.city for stop in copy] == ["Симферополь", "Алушта", "Ялта"]
    assert copy[0].departure_time == time(8, 0)
    assert copy[2].arrival_time == time(10, 0)


def test_reverse_walks_the_points_backwards_keeping_every_duration() -> None:
    """The return leg drives and waits exactly as long — only the order changes."""
    back = reversed_stops(_DAY_ROUTE)

    assert [stop.city for stop in back] == ["Ялта", "Алушта", "Симферополь"]
    # Leaves at the hour the outbound did: when the way back runs is the dispatcher's to say.
    assert back[0].departure_time == time(8, 0)
    # Outbound: 60 minutes to the middle stop, a 10-minute wait, 50 to the end. Back: 50, 10, 60.
    assert back[1].arrival_time == time(8, 50)
    assert back[1].departure_time == time(9, 0)
    assert back[2].arrival_time == time(10, 0)


def test_reverse_mirrors_what_each_stop_is_for() -> None:
    """A stop that only drops off on the way there only picks up on the way back: same city,
    now the one being left."""
    route = (
        _row(0, "Симферополь", arrival=None, departure="08:00", dropoff=False),
        _row(1, "Ашан", arrival="08:15", departure="08:20", dropoff=False),
        _row(2, "Автовокзал", arrival="10:00", departure="10:10", pickup=False),
        _row(3, "Ялта", arrival="10:30", departure=None, pickup=False),
    )

    back = reversed_stops(route)

    roles = [(stop.pickup_allowed, stop.dropoff_allowed) for stop in back]
    assert roles[0] == (True, False), "the terminus became the origin, so boarding opens there"
    assert roles[1] == (True, False), "the second point of the origin city has to board"
    assert roles[2] == (False, True), "the last point before the terminus has to let passengers off"
    assert roles[3] == (False, True)


def test_reverse_rolls_over_midnight_on_its_own() -> None:
    """A night route: day offsets are recomputed from the durations, not carried over as they were."""
    night = (
        _row(0, "Симферополь", arrival=None, departure="23:40", dropoff=False),
        _row(1, "Алушта", arrival="02:00", departure="02:10", day_offset=1),
        _row(2, "Ялта", arrival="06:10", departure=None, day_offset=1, pickup=False),
    )

    back = reversed_stops(night)

    assert back[0].departure_time == time(23, 40)
    assert [stop.day_offset for stop in back] == [0, 1, 1]
    # Outbound: 2h20 + a 10-minute wait + 4h00. Back: 4h00 + 10 + 2h20 — the same 6h30.
    assert back[1].arrival_time == time(3, 40)
    assert back[1].departure_time == time(3, 50)
    assert back[2].arrival_time == time(6, 10)


def test_endpoints_of_a_reversed_route_carry_only_their_own_time() -> None:
    back = reversed_stops(_DAY_ROUTE)

    assert back[0].arrival_time is None
    assert back[-1].departure_time is None
    assert back[0].day_offset == 0


def test_fares_mirror_so_the_matrix_is_not_retyped() -> None:
    """The return leg is the same matrix inside out: 28 fares are not typed a second time."""
    prices = (_price(0, 1, "300.00"), _price(0, 2, "500.00"), _price(1, 2, "250.00"))

    mirrored = {
        (price.from_position, price.to_position): price.amount
        for price in reversed_prices(prices, stop_count=3)
    }

    assert mirrored[(0, 2)] == Decimal("500.00"), "the way back costs what the way there cost"
    assert mirrored[(0, 1)] == Decimal("250.00"), "each mirrored pair inherits its own fare"
    assert mirrored[(1, 2)] == Decimal("300.00")


def test_reverse_moves_the_start_rather_than_putting_a_wait_across_midnight() -> None:
    """A route stop carries one day for both of its times, so a wait cannot span two days.

    Mirrored, «A 20:00 → B 23:00/23:20 → C 03:00 (+1)» puts B's wait at 23:40–00:00, and the
    single `day_offset` can only be one of those days: written down, the stop arrives after
    it departs and the whole duplication dies on validation. Where the return leg starts is
    the one thing the dispatcher is expected to set anyway, so it moves by the few minutes
    that take the wait off the boundary — and everything that actually carries meaning, the
    legs and the waits, is unchanged.
    """
    night = (
        _row(0, "A", arrival=None, departure="20:00", dropoff=False),
        _row(1, "B", arrival="23:00", departure="23:20"),
        _row(2, "C", arrival="03:00", departure=None, day_offset=1, pickup=False),
    )

    back = reversed_stops(night)

    assert [stop.day_offset for stop in back] == [0, 1, 1]
    assert back[0].departure_time == time(20, 20), "moved by the twenty minutes of the wait itself"
    # Both on the far side of midnight, which is the whole point: one day covers both times.
    assert back[1].arrival_time == time(0, 0)
    assert back[1].departure_time == time(0, 20)
    assert back[2].arrival_time == time(3, 20)
