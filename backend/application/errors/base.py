"""Base application-layer error primitives."""

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable machine-readable error codes."""

    DISPATCHER_UNAUTHORIZED = "DISPATCHER_UNAUTHORIZED"
    DISPATCHER_FORBIDDEN = "DISPATCHER_FORBIDDEN"

    CUSTOMER_UNAUTHORIZED = "CUSTOMER_UNAUTHORIZED"
    CUSTOMER_NOT_REGISTERED = "CUSTOMER_NOT_REGISTERED"

    TRIP_NOT_FOUND = "TRIP_NOT_FOUND"
    TRIP_VERSION_CONFLICT = "TRIP_VERSION_CONFLICT"
    TRIP_NOT_BOOKABLE = "TRIP_NOT_BOOKABLE"
    TRIP_HAS_BOOKINGS = "TRIP_HAS_BOOKINGS"
    TRIP_CANNOT_CANCEL = "TRIP_CANNOT_CANCEL"
    TRIP_CANNOT_UPDATE = "TRIP_CANNOT_UPDATE"
    TRIP_VALIDATION = "TRIP_VALIDATION"

    CITY_NOT_FOUND = "CITY_NOT_FOUND"
    STOP_NOT_FOUND = "STOP_NOT_FOUND"
    DICTIONARY_ENTRY_EXISTS = "DICTIONARY_ENTRY_EXISTS"
    DICTIONARY_ENTRY_IN_USE = "DICTIONARY_ENTRY_IN_USE"

    CONTENT_VERSION_CONFLICT = "CONTENT_VERSION_CONFLICT"

    MEDIA_NOT_FOUND = "MEDIA_NOT_FOUND"
    MEDIA_TOO_LARGE = "MEDIA_TOO_LARGE"
    MEDIA_UNSUPPORTED_TYPE = "MEDIA_UNSUPPORTED_TYPE"
    MEDIA_IN_USE = "MEDIA_IN_USE"
    MEDIA_STORAGE_UNAVAILABLE = "MEDIA_STORAGE_UNAVAILABLE"

    ROUTE_NOT_FOUND = "ROUTE_NOT_FOUND"
    ROUTE_NAME_TAKEN = "ROUTE_NAME_TAKEN"
    ROUTE_HAS_NO_STOPS = "ROUTE_HAS_NO_STOPS"
    ROUTE_HAS_TRIPS = "ROUTE_HAS_TRIPS"

    VEHICLE_NOT_FOUND = "VEHICLE_NOT_FOUND"
    VEHICLE_PLATE_TAKEN = "VEHICLE_PLATE_TAKEN"

    DRIVER_NOT_FOUND = "DRIVER_NOT_FOUND"
    DRIVER_PHONE_TAKEN = "DRIVER_PHONE_TAKEN"

    BOOKING_NOT_FOUND = "BOOKING_NOT_FOUND"
    BOOKING_NO_SEATS_AVAILABLE = "BOOKING_NO_SEATS_AVAILABLE"
    BOOKING_CANNOT_CANCEL = "BOOKING_CANNOT_CANCEL"
    BOOKING_NOT_PAYABLE = "BOOKING_NOT_PAYABLE"
    BOOKING_INVALID_INTERVAL = "BOOKING_INVALID_INTERVAL"
    BOOKING_PRICE_CHANGED = "BOOKING_PRICE_CHANGED"
    BOOKING_IDEMPOTENCY_CONFLICT = "BOOKING_IDEMPOTENCY_CONFLICT"
    BOOKING_IDENTITY_AMBIGUOUS = "BOOKING_IDENTITY_AMBIGUOUS"

    SMS_PROVIDER_NOT_CONFIGURED = "SMS_PROVIDER_NOT_CONFIGURED"
    SMS_DELIVERY_FAILED = "SMS_DELIVERY_FAILED"

    VERIFICATION_PHONE_INVALID = "VERIFICATION_PHONE_INVALID"
    VERIFICATION_TOO_SOON = "VERIFICATION_TOO_SOON"
    VERIFICATION_SEND_LIMIT_REACHED = "VERIFICATION_SEND_LIMIT_REACHED"
    VERIFICATION_CODE_EXPIRED = "VERIFICATION_CODE_EXPIRED"
    VERIFICATION_CODE_INVALID = "VERIFICATION_CODE_INVALID"
    VERIFICATION_ATTEMPTS_EXHAUSTED = "VERIFICATION_ATTEMPTS_EXHAUSTED"

    REQUEST_INVALID = "REQUEST_INVALID"

    INFRASTRUCTURE_DATABASE_UNAVAILABLE = "INFRASTRUCTURE_DATABASE_UNAVAILABLE"
    INFRASTRUCTURE_REDIS_UNAVAILABLE = "INFRASTRUCTURE_REDIS_UNAVAILABLE"


class ApplicationError(Exception):
    """Base class for application use-case errors."""

    error_code: ErrorCode
    #: What a passenger or dispatcher reads. Russian, because it is shown to them as it is.
    message: str
    #: What the API contract says about this response, in English like the rest of the schema.
    #: Falls back to the message when a class does not set one, so an error is never
    #: documented as nothing at all.
    description: str = ""

    def __init__(
        self,
        error_code: ErrorCode | None = None,
        message: str | None = None,
        description: str = "",
    ) -> None:
        """Initialize an application error, optionally overriding class-level defaults."""
        if error_code is not None:
            self.error_code = error_code
        if message is not None:
            self.message = message
        # `self.description` still reads the class attribute here, so a class that set one
        # keeps it; only a class that did not falls back to its own message.
        self.description = description or self.description or self.message
        super().__init__(self.message)

    def to_response(self) -> dict[str, dict[str, str]]:
        """Convert the error to the common JSON response body."""
        return {"error": {"code": self.error_code.value, "message": self.message}}
