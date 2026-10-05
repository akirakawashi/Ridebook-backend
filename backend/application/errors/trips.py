"""Trip-related application errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class TripNotFoundError(ApplicationError):
    """Raised when a trip does not exist."""

    error_code = ErrorCode.TRIP_NOT_FOUND
    message = "рейс не найден"
    description = "No trip answers to this id."


class TripVersionConflictError(ApplicationError):
    """Raised when a trip was modified by another request (optimistic concurrency)."""

    error_code = ErrorCode.TRIP_VERSION_CONFLICT
    message = "рейс был изменён другим запросом"
    description = "The trip was changed by another request since it was read."


class TripNotBookableError(ApplicationError):
    """Raised when a trip is cancelled or already departed and cannot be booked."""

    error_code = ErrorCode.TRIP_NOT_BOOKABLE
    message = "рейс недоступен для бронирования"
    description = "The trip is cancelled or already departed and sells nothing."


class TripHasBookingsError(ApplicationError):
    """Raised when a trip with bookings is deleted; cancel the trip instead."""

    error_code = ErrorCode.TRIP_HAS_BOOKINGS
    message = "у рейса есть брони — отмените рейс вместо удаления"
    description = "The trip carries bookings; cancel it instead of deleting it."


class TripCannotCancelError(ApplicationError):
    """Raised when the dispatcher tries to cancel a completed trip."""

    error_code = ErrorCode.TRIP_CANNOT_CANCEL
    message = "завершённый рейс нельзя отменить"
    description = "A completed trip cannot be cancelled."


class TripCannotUpdateError(ApplicationError):
    """Raised when the dispatcher tries to update a completed trip."""

    error_code = ErrorCode.TRIP_CANNOT_UPDATE
    message = "завершённый рейс нельзя редактировать"
    description = "A completed trip cannot be edited."


class TripValidationError(ApplicationError):
    """Raised when trip data is invalid (e.g. departure in the past)."""

    error_code = ErrorCode.TRIP_VALIDATION
    message = "некорректные данные рейса"
    description = "The trip content is not valid — the message names what exactly."
