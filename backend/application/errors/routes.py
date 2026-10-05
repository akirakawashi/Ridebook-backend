"""Route-template application errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class RouteNotFoundError(ApplicationError):
    """Raised when a route template does not exist."""

    error_code = ErrorCode.ROUTE_NOT_FOUND
    message = "маршрут не найден"
    description = "No route answers to this id."


class RouteNameTakenError(ApplicationError):
    """Raised when another route already carries the same name."""

    error_code = ErrorCode.ROUTE_NAME_TAKEN
    message = "маршрут с таким названием уже существует"
    description = "Another route already carries this name."


class RouteHasNoStopsError(ApplicationError):
    """Raised when a route stored without a usable stop sequence is generated from."""

    error_code = ErrorCode.ROUTE_HAS_NO_STOPS
    message = "у маршрута нет остановок"
    description = "The route has no usable stop sequence to generate a trip from."


class RouteHasTripsError(ApplicationError):
    """Raised when a route with generated trips is deleted instead of archived."""

    error_code = ErrorCode.ROUTE_HAS_TRIPS
    # States the fact rather than an instruction: the route may already be archived, and
    # telling the dispatcher to retire it would be advice to do what is already done.
    message = "из маршрута уже созданы рейсы — такой маршрут только снимается с работы, но не удаляется"
    description = "Trips were already generated from this route; retire it instead of deleting it."
