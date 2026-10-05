"""OpenAPI response helpers and HTTP status mapping for application errors."""

from collections.abc import Sequence
from http import HTTPStatus
from typing import Any

from pydantic_core import ErrorDetails

from backend.application.errors import (
    ApplicationError,
    BookingCannotCancelError,
    BookingIdempotencyConflictError,
    BookingIdentityAmbiguousError,
    BookingInvalidIntervalError,
    BookingNotFoundError,
    BookingNotPayableError,
    BookingPriceChangedError,
    CityNotFoundError,
    ContentVersionConflictError,
    CustomerNotRegisteredError,
    CustomerUnauthorizedError,
    DictionaryEntryExistsError,
    DictionaryEntryInUseError,
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    DriverNotFoundError,
    DriverPhoneTakenError,
    InfrastructureDatabaseUnavailableError,
    InfrastructureRedisUnavailableError,
    MediaInUseError,
    MediaNotFoundError,
    MediaStorageUnavailableError,
    MediaTooLargeError,
    MediaUnsupportedTypeError,
    NoSeatsAvailableError,
    RequestInvalidError,
    RouteHasNoStopsError,
    RouteHasTripsError,
    RouteNameTakenError,
    RouteNotFoundError,
    SmsDeliveryFailedError,
    SmsProviderNotConfiguredError,
    StopNotFoundError,
    TripCannotCancelError,
    TripCannotUpdateError,
    TripHasBookingsError,
    TripNotBookableError,
    TripNotFoundError,
    TripValidationError,
    TripVersionConflictError,
    VehicleNotFoundError,
    VehiclePlateTakenError,
    VerificationAttemptsExhaustedError,
    VerificationCodeExpiredError,
    VerificationCodeInvalidError,
    VerificationPhoneInvalidError,
    VerificationSendLimitReachedError,
    VerificationTooSoonError,
)

ERROR_STATUS_CODES: dict[type[ApplicationError], HTTPStatus] = {
    DispatcherUnauthorizedError: HTTPStatus.UNAUTHORIZED,
    DispatcherForbiddenError: HTTPStatus.FORBIDDEN,
    CustomerUnauthorizedError: HTTPStatus.UNAUTHORIZED,
    CustomerNotRegisteredError: HTTPStatus.NOT_FOUND,
    TripNotFoundError: HTTPStatus.NOT_FOUND,
    TripVersionConflictError: HTTPStatus.CONFLICT,
    TripNotBookableError: HTTPStatus.CONFLICT,
    TripHasBookingsError: HTTPStatus.CONFLICT,
    TripCannotCancelError: HTTPStatus.CONFLICT,
    TripCannotUpdateError: HTTPStatus.CONFLICT,
    TripValidationError: HTTPStatus.UNPROCESSABLE_ENTITY,
    RequestInvalidError: HTTPStatus.UNPROCESSABLE_ENTITY,
    BookingNotFoundError: HTTPStatus.NOT_FOUND,
    NoSeatsAvailableError: HTTPStatus.CONFLICT,
    BookingCannotCancelError: HTTPStatus.CONFLICT,
    BookingNotPayableError: HTTPStatus.CONFLICT,
    BookingInvalidIntervalError: HTTPStatus.UNPROCESSABLE_ENTITY,
    BookingPriceChangedError: HTTPStatus.CONFLICT,
    BookingIdempotencyConflictError: HTTPStatus.CONFLICT,
    BookingIdentityAmbiguousError: HTTPStatus.UNPROCESSABLE_ENTITY,
    CityNotFoundError: HTTPStatus.NOT_FOUND,
    ContentVersionConflictError: HTTPStatus.CONFLICT,
    DictionaryEntryExistsError: HTTPStatus.CONFLICT,
    DictionaryEntryInUseError: HTTPStatus.CONFLICT,
    StopNotFoundError: HTTPStatus.NOT_FOUND,
    RouteNotFoundError: HTTPStatus.NOT_FOUND,
    RouteNameTakenError: HTTPStatus.CONFLICT,
    RouteHasNoStopsError: HTTPStatus.CONFLICT,
    RouteHasTripsError: HTTPStatus.CONFLICT,
    VehicleNotFoundError: HTTPStatus.NOT_FOUND,
    VehiclePlateTakenError: HTTPStatus.CONFLICT,
    DriverNotFoundError: HTTPStatus.NOT_FOUND,
    DriverPhoneTakenError: HTTPStatus.CONFLICT,
    MediaNotFoundError: HTTPStatus.NOT_FOUND,
    MediaTooLargeError: HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    MediaUnsupportedTypeError: HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
    MediaInUseError: HTTPStatus.CONFLICT,
    MediaStorageUnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
    InfrastructureDatabaseUnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
    InfrastructureRedisUnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
    SmsProviderNotConfiguredError: HTTPStatus.SERVICE_UNAVAILABLE,
    SmsDeliveryFailedError: HTTPStatus.SERVICE_UNAVAILABLE,
    VerificationPhoneInvalidError: HTTPStatus.UNPROCESSABLE_ENTITY,
    VerificationTooSoonError: HTTPStatus.TOO_MANY_REQUESTS,
    VerificationSendLimitReachedError: HTTPStatus.TOO_MANY_REQUESTS,
    VerificationAttemptsExhaustedError: HTTPStatus.TOO_MANY_REQUESTS,
    VerificationCodeInvalidError: HTTPStatus.BAD_REQUEST,
    VerificationCodeExpiredError: HTTPStatus.GONE,
}

ErrorResponseSpec = type[ApplicationError] | ApplicationError


def get_error_status_code(error: ApplicationError) -> HTTPStatus:
    """Return the HTTP status code configured for an application error."""
    status_code = ERROR_STATUS_CODES.get(type(error))
    if status_code is None:
        msg = f"{type(error).__name__} has no API status mapping"
        raise TypeError(msg)
    return status_code


def create_error_schema(
    code_value: str | list[str] | None = None,
    message_example: str | None = None,
) -> dict[str, Any]:
    """Create the nested ``{"error": {"code": ..., "message": ...}}`` schema."""
    code_schema: dict[str, Any] = {"type": "string"}
    if isinstance(code_value, list):
        code_schema["enum"] = code_value
    elif code_value:
        code_schema["example"] = code_value

    message_schema: dict[str, Any] = {"type": "string"}
    if message_example:
        message_schema["example"] = message_example

    return {
        "type": "object",
        "properties": {
            "error": {
                "type": "object",
                "properties": {"code": code_schema, "message": message_schema},
            },
        },
    }


def to_openapi_response(error: ApplicationError) -> dict[str, Any]:
    """Convert an application error instance to a FastAPI OpenAPI response entry."""
    return {
        "description": error.description,
        "content": {
            "application/json": {
                "schema": create_error_schema(
                    code_value=error.error_code.value, message_example=error.message
                ),
                "example": error.to_response(),
            },
        },
    }


def build_error_responses(*exception_specs: ErrorResponseSpec) -> dict[int | str, dict[str, Any]]:
    """Build FastAPI ``responses`` metadata from application error classes or instances."""
    grouped_by_status: dict[HTTPStatus, list[ApplicationError]] = {}

    for error_spec in exception_specs:
        if isinstance(error_spec, ApplicationError):
            instance = error_spec
        else:
            if not issubclass(error_spec, ApplicationError):
                msg = f"{error_spec.__name__} must inherit from ApplicationError"
                raise TypeError(msg)
            instance = error_spec()
        grouped_by_status.setdefault(get_error_status_code(instance), []).append(instance)

    responses: dict[int | str, dict[str, Any]] = {}
    for status_code, instances in grouped_by_status.items():
        if len(instances) == 1:
            responses[status_code] = to_openapi_response(instances[0])
            continue
        combined_description = " || ".join(
            f"{inst.error_code.value}: {inst.description}" for inst in instances
        )
        examples = {
            inst.error_code.value: {"summary": inst.error_code.value, "value": inst.to_response()}
            for inst in instances
        }
        responses[status_code] = {
            "description": combined_description,
            "content": {
                "application/json": {
                    "schema": create_error_schema(code_value=[inst.error_code.value for inst in instances]),
                    "examples": examples,
                },
            },
        }

    return responses


#: What FastAPI puts at the head of `loc` to say which half of the request it read the value
#: from. What follows is the field's own path, and that is the part a person is looking for.
_VALUE_SOURCES = frozenset({"body", "query", "path", "header", "cookie"})


def request_invalid(failures: Sequence[ErrorDetails]) -> RequestInvalidError:
    """Turn what pydantic itself refused into the error the rest of the API speaks.

    Only pydantic's own complaints reach here — a missing field, a bound, a type — and they
    are its own English words, so the field is named in front of them. The project's own
    rules never come this way: they raise `RequestInvalidError` where they are written, and
    pydantic passes anything that is not a `ValueError` straight out of validation.

    The first complaint and only the first: a form shows one line, and a reader told five
    things at once reads none of them. The rest are one correction away from being said.
    """
    if not failures:
        return RequestInvalidError()
    failure = failures[0]
    field = ".".join(str(part) for part in failure["loc"] if part not in _VALUE_SOURCES)
    return RequestInvalidError(message=f"{field}: {failure['msg']}" if field else failure["msg"])
