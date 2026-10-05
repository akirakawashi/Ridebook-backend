"""Pure segment-inventory calculations shared by trip and booking use cases."""

from collections.abc import Sequence
from typing import Protocol


class SeatInterval(Protocol):
    """Anything that holds seats over a half-open stop interval.

    Structural on purpose: the persisted ``Booking`` row satisfies it without
    importing it here, so this arithmetic stays independent of the storage layer
    and can be exercised with plain objects.
    """

    from_position: int
    to_position: int
    seats_count: int


def segment_loads(segment_count: int, bookings: Sequence[SeatInterval]) -> tuple[int, ...]:
    """Return occupied seats for every adjacent segment.

    Each holder occupies the half-open interval ``[from_position, to_position)``. Callers pass
    only the bookings that still hold their seats, which in this domain means the confirmed
    ones: a booking is `CONFIRMED` or `CANCELLED` and nothing in between. There is no pending
    state and no expiry — booking requires a phone that answered a code, so there is nobody to
    hold a seat «на время раздумья» against.
    """
    deltas = [0] * (segment_count + 1)
    for booking in bookings:
        start = max(0, booking.from_position)
        end = min(segment_count, booking.to_position)
        if start >= end:
            continue
        deltas[start] += booking.seats_count
        deltas[end] -= booking.seats_count

    occupied = 0
    loads: list[int] = []
    for position in range(segment_count):
        occupied += deltas[position]
        loads.append(occupied)
    return tuple(loads)


def interval_free_seats(
    *,
    total_seats: int,
    loads: Sequence[int],
    from_position: int,
    to_position: int,
) -> int:
    """Return the bottleneck availability over a non-empty forward interval."""
    interval = loads[from_position:to_position]
    if not interval:
        return 0
    return min(max(0, total_seats - occupied) for occupied in interval)
