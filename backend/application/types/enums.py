"""Domain enumerations — the vocabulary every layer speaks.

These belong to the domain, not to a transport or a storage engine, so they live
in the application layer: the API serializes them and the database persists them,
but neither owns them. How they are stored is a separate concern (see
``backend.infrastructure.database.types.columns``).
"""

from enum import StrEnum


class TripStatus(StrEnum):
    """Lifecycle status of a trip."""

    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"


class BookingStatus(StrEnum):
    """Whether a booking still holds its seats.

    A booking is confirmed the moment it is made — it cannot be made without a phone that
    answered a code, so there is nothing to wait for and no hold that lapses on its own.
    Seats come back only when somebody cancels. Whether the seat has been paid for is a
    separate question, and ``PaymentStatus`` is the one that answers it.
    """

    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class PaymentStatus(StrEnum):
    """Mock-payment status of a booking, independent of whether the booking holds its seats."""

    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"


class AdminTripStatusFilter(StrEnum):
    """Dispatcher-facing filters for persisted and derived trip states.

    Here rather than beside the trip contracts because all three layers speak it: the API
    accepts it, the use case passes it through, and the query builds a predicate out of it.
    Kept anywhere narrower, the database layer would have to spell these words again as
    string literals — and a filter named in two places is a filter that will disagree.
    """

    ALL = "all"
    SCHEDULED = "scheduled"
    ACTIVE = "active"
    FULL = "full"
    DEPARTED = "departed"
    CANCELLED = "cancelled"


class TripListSort(StrEnum):
    """Supported deterministic orders for the public trip feed.

    Shared with the query for the same reason the status filters are: the ordering it names
    is also the ordering the keyset cursor is built from, and those two must never drift.
    """

    TIME = "time"
    PRICE = "price"


class AuditAction(StrEnum):
    """Auditable dispatcher actions."""

    TRIP_CREATED = "trip_created"
    TRIP_UPDATED = "trip_updated"
    TRIP_CANCELLED = "trip_cancelled"
    TRIP_DELETED = "trip_deleted"
    ROUTE_CREATED = "route_created"
    ROUTE_UPDATED = "route_updated"
    ROUTE_ARCHIVED = "route_archived"
    ROUTE_DELETED = "route_deleted"
    BOOKING_CANCELLED = "booking_cancelled"
    BOOKING_PAID = "booking_paid"
    DICTIONARY_UPDATED = "dictionary_updated"
    DICTIONARY_DELETED = "dictionary_deleted"
    CONTENT_UPDATED = "content_updated"
    MEDIA_UPLOADED = "media_uploaded"
    MEDIA_DELETED = "media_deleted"


class AuditTargetType(StrEnum):
    """Entity type an audit-log entry refers to."""

    TRIP = "trip"
    ROUTE = "route"
    BOOKING = "booking"
    DICTIONARY = "dictionary"
    CONTENT = "content"
    MEDIA = "media"
