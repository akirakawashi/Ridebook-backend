"""Vehicle-registry application errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class VehicleNotFoundError(ApplicationError):
    """Raised when a vehicle does not exist."""

    error_code = ErrorCode.VEHICLE_NOT_FOUND
    message = "транспортное средство не найдено"
    description = "No vehicle answers to this id."


class VehiclePlateTakenError(ApplicationError):
    """Raised when another vehicle already carries the same registration number."""

    error_code = ErrorCode.VEHICLE_PLATE_TAKEN
    message = "транспортное средство с таким госномером уже есть"
    description = "Another vehicle already carries this registration number."
