"""Infrastructure-related application errors, and what counts as one."""

from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from backend.application.errors.base import ApplicationError, ErrorCode


def is_database_unavailable(error: Exception) -> bool:
    """Return True when an exception means the database could not be reached.

    `DBAPIError` is the common ancestor of `IntegrityError`, `ProgrammingError`, `DataError`
    and `InternalError`, so matching it whole declares every violated constraint and every
    malformed statement to be an outage. It belongs here only with `connection_invalidated`,
    which is the driver saying the connection itself is gone; anything else it covers is a
    defect in this service and has to stay visible as one.

    The rule lives next to the error it justifies because two callers need it and neither may
    import the other: the session lifecycle decides how loudly to log a rollback, and the API
    boundary decides whether a request becomes a 503.
    """
    if isinstance(error, (ConnectionError, TimeoutError, InterfaceError, OperationalError)):
        return True
    return isinstance(error, DBAPIError) and error.connection_invalidated


class InfrastructureDatabaseUnavailableError(ApplicationError):
    """Raised when the database is unreachable during a request."""

    error_code = ErrorCode.INFRASTRUCTURE_DATABASE_UNAVAILABLE
    message = "база данных временно недоступна"
    description = "The database could not be reached while handling the request."


class InfrastructureRedisUnavailableError(ApplicationError):
    """Raised when Redis is unreachable during a request.

    Everything that proves a phone number lives there, so this is not a degraded mode with a
    slower fallback: while it lasts, nobody can confirm a number and nobody can book.
    """

    error_code = ErrorCode.INFRASTRUCTURE_REDIS_UNAVAILABLE
    message = "сервис подтверждения временно недоступен"
    description = "The verification store could not be reached while handling the request."
