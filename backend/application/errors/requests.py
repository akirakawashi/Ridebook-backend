"""The error a request that never reached a use case comes back as."""

from backend.application.errors.base import ApplicationError, ErrorCode


class RequestInvalidError(ApplicationError):
    """Raised when a value breaks a rule of the model it is read into.

    Every other error in this package is raised by a use case; this one is raised by the
    models themselves, before any use case runs. The rules are the project's own and are
    written in Russian for the person who will read them — «остановки рейса не должны
    повторяться» — so they are raised as this error rather than as `ValueError`: pydantic
    wraps a `ValueError` into a `ValidationError` of its own and the text arrives as one
    entry of a list nobody unpacks, while anything else passes straight through validation
    to the boundary that serializes it like any other error of this project.

    Pydantic's own complaints — a missing field, a bound, a type — still arrive as a
    `ValidationError`, and `api/error_responses.request_invalid` turns those into this same
    error so that a client parses one envelope and not two.
    """

    error_code = ErrorCode.REQUEST_INVALID
    message = "проверьте введённые данные"
    description = "The request body breaks a rule of the model it is read into."
