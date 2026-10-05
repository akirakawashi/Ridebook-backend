"""Driver-registry application errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class DriverNotFoundError(ApplicationError):
    """Raised when a driver does not exist."""

    error_code = ErrorCode.DRIVER_NOT_FOUND
    message = "водитель не найден"
    description = "No driver answers to this id."


class DriverPhoneTakenError(ApplicationError):
    """Raised when another driver already carries the same phone number."""

    error_code = ErrorCode.DRIVER_PHONE_TAKEN
    message = "водитель с таким телефоном уже есть"
    description = "Another driver already carries this phone number."
