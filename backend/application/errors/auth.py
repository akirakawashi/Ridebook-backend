"""Dispatcher access errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class DispatcherUnauthorizedError(ApplicationError):
    """Raised when the dispatcher access password is missing or malformed."""

    error_code = ErrorCode.DISPATCHER_UNAUTHORIZED
    message = "требуется пароль диспетчера"
    description = "The dispatcher password is missing or malformed."


class DispatcherForbiddenError(ApplicationError):
    """Raised when the dispatcher access password is incorrect."""

    error_code = ErrorCode.DISPATCHER_FORBIDDEN
    message = "неверный пароль диспетчера"
    description = "The dispatcher password is wrong."
