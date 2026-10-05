"""Shared SQL predicate builders reused across repository queries.

Kept separate from any single repository so trip and booking queries can share
the same rule without importing one another.
"""

from sqlalchemy import ColumnElement
from sqlmodel import col

from backend.application.types.enums import BookingStatus
from backend.infrastructure.database.tables import Booking


def active_booking_condition() -> ColumnElement[bool]:
    """Return the SQL predicate for a booking that currently holds its seats.

    Single source of the "active booking" rule, so trips and bookings always agree on which
    bookings occupy seats. One status wide since holds stopped expiring, and still a function
    rather than a constant: it is the rule that is shared, and the day it grows a second
    clause again, it grows it in one place.
    """
    return col(Booking.status) == BookingStatus.CONFIRMED
