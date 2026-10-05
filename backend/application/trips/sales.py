"""When a seat stops being sellable.

Selling closes a configured number of minutes before boarding, so that nobody buys a place
on a bus already pulling away from the stop they meant to catch it at. The rule reads as one
line, and that is exactly why it was written three times — in the feed's filter, on the trip
card, and in the booking itself. Three spellings of one rule agree only while the cutoff is
zero, which is its default and therefore the only value anybody has run.
"""

from datetime import datetime, timedelta


def last_sellable_departure(now: datetime, cutoff_minutes: int) -> datetime:
    """Return the departure a stop must still be later than for its seats to be on sale.

    Phrased as a departure rather than as a deadline so that every caller asks the same
    question of the same value: «is this stop's departure later than this?» — a comparison a
    SQL filter can make as easily as a use case can.
    """
    return now + timedelta(minutes=cutoff_minutes)
