"""Copying a route, and copying it backwards.

Reversing is what makes duplication worth having: the return leg visits the same points in
the opposite order at the same fares, and re-typing an N×(N−1)/2 price matrix by hand is
exactly the work the template was supposed to remove.

Everything here is arithmetic on a single minute axis — no database, no session. It sits in
its own module for that reason: a mistake in the day rollover is the most expensive kind
this domain has, and it should be reachable by a test that needs nothing but numbers.
"""

from collections.abc import Sequence
from datetime import time

from backend.application.errors import RouteHasNoStopsError, TripValidationError
from backend.application.routes.models import RoutePriceDefinitionDTO, RouteStopDefinitionDTO
from backend.application.routes.roles import stop_roles
from backend.infrastructure.database.repositories import RouteStopRowDTO
from backend.infrastructure.database.tables import RoutePrice

MINUTES_PER_DAY = 24 * 60


def copied_stops(rows: Sequence[RouteStopRowDTO]) -> tuple[RouteStopDefinitionDTO, ...]:
    """Repeat the stops of a route unchanged, in the order they are driven."""
    return tuple(
        RouteStopDefinitionDTO(
            city=row.city_name,
            stop=row.stop_name,
            arrival_time=row.stop.arrival_time,
            departure_time=row.stop.departure_time,
            day_offset=row.stop.day_offset,
            pickup_allowed=row.stop.pickup_allowed,
            dropoff_allowed=row.stop.dropoff_allowed,
        )
        for row in rows
    )


def copied_prices(prices: Sequence[RoutePrice]) -> tuple[RoutePriceDefinitionDTO, ...]:
    """Repeat the fare matrix unchanged."""
    return tuple(
        RoutePriceDefinitionDTO(
            from_position=price.from_position, to_position=price.to_position, amount=price.amount
        )
        for price in prices
    )


def reversed_stops(rows: Sequence[RouteStopRowDTO]) -> tuple[RouteStopDefinitionDTO, ...]:
    """Walk the same points backwards, preserving how long each leg and each stop takes.

    Carrying the original clock over verbatim would run the schedule backwards and fail
    validation outright. What actually transfers is the shape of the journey: the return
    leg leaves at the hour the original did, spends the same time between the same pair
    of points, and waits the same minutes at each stop — so a night route rolls over
    midnight on its own. The departure hour is the one thing only the dispatcher knows,
    and it is the one thing they are expected to change.

    What a stop is for mirrors with the direction. A point where the outbound run only
    lets passengers off is a point where the return run only lets them on: it sits in
    the city the bus is now leaving. Carrying the two flags over unswapped left the
    second boarding point of the origin city marked drop-off only, so the return leg
    could sell nothing from it.
    """
    timeline = [_stop_minutes(row) for row in rows]
    base = timeline[0][1]
    if base is None:
        raise RouteHasNoStopsError

    backwards = list(reversed(rows))
    last = len(backwards) - 1
    moments: list[tuple[int | None, int | None]] = []
    cursor = 0
    for index in range(len(backwards)):
        forward = len(rows) - 1 - index
        if index == 0:
            moments.append((None, cursor))
            continue
        arrival_at, departure_at = timeline[forward + 1][0], timeline[forward][1]
        cursor += _leg_minutes(arrival_at, departure_at)
        if index == last:
            moments.append((cursor, None))
            continue
        dwell = _leg_minutes(timeline[forward][1], timeline[forward][0])
        moments.append((cursor, cursor + dwell))
        cursor += dwell

    base = _start_clear_of_midnight(base, moments)
    return tuple(
        _reversed_stop(row, index, last, arrival=arrival, departure=departure, base=base)
        for index, (row, (arrival, departure)) in enumerate(zip(backwards, moments, strict=True))
    )


def reversed_prices(prices: Sequence[RoutePrice], stop_count: int) -> tuple[RoutePriceDefinitionDTO, ...]:
    """Mirror the fare matrix: what cost X from i to j costs X from j to i on the way back."""
    last = stop_count - 1
    return tuple(
        RoutePriceDefinitionDTO(
            from_position=last - price.to_position,
            to_position=last - price.from_position,
            amount=price.amount,
        )
        for price in prices
    )


def _reversed_stop(
    row: RouteStopRowDTO,
    index: int,
    last: int,
    *,
    arrival: int | None,
    departure: int | None,
    base: int,
) -> RouteStopDefinitionDTO:
    """Place one mirrored stop back on the clock, with its roles mirrored too.

    A point the outbound run only drops off at is a point the return run only picks up
    from: it sits in the city the bus is now leaving. Swapping the two flags is what the
    direction change means; forcing the endpoints on top of that is the same rule every
    generated run obeys.
    """
    roles = stop_roles(
        index,
        last,
        pickup_allowed=row.stop.dropoff_allowed,
        dropoff_allowed=row.stop.pickup_allowed,
    )
    return RouteStopDefinitionDTO(
        city=row.city_name,
        stop=row.stop_name,
        arrival_time=_clock(base, arrival),
        departure_time=_clock(base, departure),
        day_offset=_day_offset(base, departure if departure is not None else arrival),
        pickup_allowed=roles.pickup_allowed,
        dropoff_allowed=roles.dropoff_allowed,
    )


def _start_clear_of_midnight(base: int, moments: Sequence[tuple[int | None, int | None]]) -> int:
    """Return a starting minute at which no stop's wait straddles midnight.

    A route stop carries one `day_offset` covering both of its times, so a wait that begins
    at 23:40 and ends at 00:00 cannot be written down at all — the stop would arrive after it
    departs. The mirrored layout is fixed except for where it starts, and where it starts is
    the one thing the dispatcher is expected to set anyway, so it moves by the few minutes
    that take every wait off the boundary. The legs and the waits — everything that carries
    meaning — are untouched.

    Candidates are the starts that put some wait exactly on midnight, which is the least a
    start has to move to clear one; the first that clears them all wins. Two waits straddling
    at once needs two stops within a wait's length of midnight, and for that there may be no
    answer — so there is a refusal rather than a route that cannot be saved.
    """
    for candidate in _candidate_starts(base, moments):
        if not any(_straddles_midnight(candidate, *moment) for moment in moments):
            return candidate
    raise TripValidationError(
        message="обратный маршрут ставит стоянку на полночь — сдвиньте время отправления и повторите",
    )


def _candidate_starts(base: int, moments: Sequence[tuple[int | None, int | None]]) -> list[int]:
    """List the starting minutes worth trying, nearest first, beginning with the one asked for."""
    shifts = {0}
    for arrival, departure in moments:
        if arrival is not None and departure is not None:
            shifts.add(-(base + arrival) % MINUTES_PER_DAY)
    return [(base + shift) % MINUTES_PER_DAY for shift in sorted(shifts)]


def _straddles_midnight(base: int, arrival: int | None, departure: int | None) -> bool:
    """Report whether a stop's wait would begin on one day and end on the next."""
    if arrival is None or departure is None:
        return False
    return _day_offset(base, arrival) != _day_offset(base, departure)


def _stop_minutes(row: RouteStopRowDTO) -> tuple[int | None, int | None]:
    """Place one route stop on a single minute axis that already includes its day offset."""

    def at(value: time | None) -> int | None:
        if value is None:
            return None
        return row.stop.day_offset * MINUTES_PER_DAY + value.hour * 60 + value.minute

    return at(row.stop.arrival_time), at(row.stop.departure_time)


def _leg_minutes(later: int | None, earlier: int | None) -> int:
    """Return a non-negative duration, treating a missing endpoint as no time at all."""
    if later is None or earlier is None:
        return 0
    return max(0, later - earlier)


def _clock(base: int, offset: int | None) -> time | None:
    """Return the wall-clock time an offset from the base lands on, wrapping past midnight."""
    if offset is None:
        return None
    minutes = (base + offset) % MINUTES_PER_DAY
    return time(hour=minutes // 60, minute=minutes % 60)


def _day_offset(base: int, offset: int | None) -> int:
    """Return how many midnights an offset from the base crosses."""
    return 0 if offset is None else (base + offset) // MINUTES_PER_DAY
