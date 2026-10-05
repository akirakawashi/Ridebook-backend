"""Booking-related application errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class BookingNotFoundError(ApplicationError):
    """Raised when a booking (or its token) does not exist."""

    error_code = ErrorCode.BOOKING_NOT_FOUND
    message = "бронирование не найдено"
    description = "No booking answers to this id or token."


class NoSeatsAvailableError(ApplicationError):
    """Raised when the requested number of seats exceeds what is free."""

    error_code = ErrorCode.BOOKING_NO_SEATS_AVAILABLE
    message = "недостаточно свободных мест"
    description = "Fewer seats are free over the chosen interval than were asked for."


class BookingCannotCancelError(ApplicationError):
    """Raised when a booking cannot be cancelled (e.g. the trip has departed)."""

    error_code = ErrorCode.BOOKING_CANNOT_CANCEL
    message = "бронирование нельзя отменить"
    description = "The booking can no longer be cancelled — its trip has left."


class BookingNotPayableError(ApplicationError):
    """Raised when a booking is cancelled or already behind it, and nothing is owed on it.

    Not raised for a booking that is simply already paid: a payment provider retries its
    callback, and the second delivery describes the same settled fact as the first.
    """

    error_code = ErrorCode.BOOKING_NOT_PAYABLE
    message = "бронирование нельзя оплатить"
    description = "Nothing is owed on this booking: it is cancelled, or its trip is behind it."


class BookingInvalidIntervalError(ApplicationError):
    """Raised when boarding/alighting stops do not form a sellable forward interval."""

    error_code = ErrorCode.BOOKING_INVALID_INTERVAL
    message = "некорректный участок поездки"
    description = "The chosen stops do not form a forward interval this trip sells."


class BookingPriceChangedError(ApplicationError):
    """Raised when checkout quotes a price or price revision that is no longer current."""

    error_code = ErrorCode.BOOKING_PRICE_CHANGED
    message = "цена изменилась — обновите данные рейса"
    description = "The quoted price or price revision is no longer the current one."


class BookingIdempotencyConflictError(ApplicationError):
    """Raised when one idempotency key is reused for a different request."""

    error_code = ErrorCode.BOOKING_IDEMPOTENCY_CONFLICT
    message = "ключ идемпотентности уже использован для другого запроса"
    description = "This idempotency key was already used for a different request."


class BookingIdentityAmbiguousError(ApplicationError):
    """Raised when one booking arrives with both a session and a confirmed phone.

    Exactly one of them must say whose booking this is. Silently preferring one would decide,
    without asking, that a seat bought for a friend on my laptop belongs to my account — and
    the passenger would only find out when their trip is missing from their own page.
    """

    error_code = ErrorCode.BOOKING_IDENTITY_AMBIGUOUS
    message = "укажите либо код подтверждения, либо вход в личный кабинет, но не оба сразу"
    description = "The request carries both a session and a confirmed phone; it must carry one."
