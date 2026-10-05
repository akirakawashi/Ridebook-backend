"""Opaque cursor helpers for the public trip feed."""

import base64
import binascii
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from backend.application.errors import TripValidationError
from backend.application.trips.models import TripModel
from backend.application.types.enums import TripListSort

#: Longest cursor the feed will parse. A cursor is a base64 payload this module writes
#: itself, so anything longer is not one — and parsing it is work done for nobody.
CURSOR_MAX_LENGTH = 512

_CURSOR_VERSION = 1
_INVALID_CURSOR_MESSAGE = "некорректный cursor выдачи"


class TripPageCursorDTO(TripModel):
    """Validated position in one deterministic public-feed ordering."""

    version: Literal[1] = _CURSOR_VERSION
    sort: TripListSort
    departure_at: AwareDatetime
    trip_id: UUID
    price: Decimal | None = None
    fingerprint: str = Field(min_length=64, max_length=64)

    @model_validator(mode="after")
    def validate_sort_key(self) -> "TripPageCursorDTO":
        """Require exactly the fields used by the selected ordering."""
        if self.sort is TripListSort.PRICE and self.price is None:
            msg = "price cursor requires a price"
            raise ValueError(msg)
        if self.sort is TripListSort.TIME and self.price is not None:
            msg = "time cursor must not contain a price"
            raise ValueError(msg)
        return self


def trip_feed_fingerprint(
    *,
    origin: str | None,
    destination: str | None,
    travel_date: date | None,
    sort: TripListSort,
) -> str:
    """Hash normalized filters so a cursor cannot be reused for another feed."""
    serialized = json.dumps(
        {
            "date": travel_date.isoformat() if travel_date is not None else None,
            "destination": _normalized_stop(destination),
            "origin": _normalized_stop(origin),
            "sort": sort.value,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode()).hexdigest()


def encode_trip_cursor(cursor: TripPageCursorDTO) -> str:
    """Serialize a cursor into a URL-safe opaque token."""
    payload = cursor.model_dump_json().encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_trip_cursor(
    value: str, *, expected_fingerprint: str, expected_sort: TripListSort
) -> TripPageCursorDTO:
    """Decode and validate a cursor against the current feed parameters."""
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.b64decode(f"{value}{padding}", altchars=b"-_", validate=True)
        cursor = TripPageCursorDTO.model_validate_json(raw)
    except binascii.Error, UnicodeDecodeError, ValidationError, ValueError:
        raise TripValidationError(message=_INVALID_CURSOR_MESSAGE) from None
    if cursor.fingerprint != expected_fingerprint or cursor.sort is not expected_sort:
        raise TripValidationError(message=_INVALID_CURSOR_MESSAGE)
    return cursor


def _normalized_stop(value: str | None) -> str | None:
    normalized = value.strip().casefold() if value is not None else ""
    return normalized or None


def make_trip_cursor(
    *,
    sort: TripListSort,
    departure_at: datetime,
    trip_id: UUID,
    price: Decimal,
    fingerprint: str,
) -> TripPageCursorDTO:
    """Build the next-page position from the last returned item."""
    return TripPageCursorDTO(
        sort=sort,
        departure_at=departure_at,
        trip_id=trip_id,
        price=price if sort is TripListSort.PRICE else None,
        fingerprint=fingerprint,
    )
