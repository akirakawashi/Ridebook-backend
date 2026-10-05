"""Application error exports."""

from .auth import DispatcherForbiddenError, DispatcherUnauthorizedError
from .base import ApplicationError, ErrorCode
from .bookings import (
    BookingCannotCancelError,
    BookingIdempotencyConflictError,
    BookingIdentityAmbiguousError,
    BookingInvalidIntervalError,
    BookingNotFoundError,
    BookingNotPayableError,
    BookingPriceChangedError,
    NoSeatsAvailableError,
)
from .content import ContentVersionConflictError
from .dictionary import (
    CityNotFoundError,
    DictionaryEntryExistsError,
    DictionaryEntryInUseError,
    StopNotFoundError,
)
from .drivers import DriverNotFoundError, DriverPhoneTakenError
from .infrastructure import (
    InfrastructureDatabaseUnavailableError,
    InfrastructureRedisUnavailableError,
    is_database_unavailable,
)
from .media import (
    MediaInUseError,
    MediaNotFoundError,
    MediaStorageUnavailableError,
    MediaTooLargeError,
    MediaUnsupportedTypeError,
)
from .requests import RequestInvalidError
from .routes import RouteHasNoStopsError, RouteHasTripsError, RouteNameTakenError, RouteNotFoundError
from .sessions import CustomerNotRegisteredError, CustomerUnauthorizedError
from .trips import (
    TripCannotCancelError,
    TripCannotUpdateError,
    TripHasBookingsError,
    TripNotBookableError,
    TripNotFoundError,
    TripValidationError,
    TripVersionConflictError,
)
from .vehicles import VehicleNotFoundError, VehiclePlateTakenError
from .verification import (
    SmsDeliveryFailedError,
    SmsProviderNotConfiguredError,
    VerificationAttemptsExhaustedError,
    VerificationCodeExpiredError,
    VerificationCodeInvalidError,
    VerificationPhoneInvalidError,
    VerificationSendLimitReachedError,
    VerificationTooSoonError,
)

__all__ = [
    "ApplicationError",
    "BookingCannotCancelError",
    "BookingIdempotencyConflictError",
    "BookingIdentityAmbiguousError",
    "BookingInvalidIntervalError",
    "BookingNotFoundError",
    "BookingNotPayableError",
    "BookingPriceChangedError",
    "CityNotFoundError",
    "ContentVersionConflictError",
    "CustomerNotRegisteredError",
    "CustomerUnauthorizedError",
    "DictionaryEntryExistsError",
    "DictionaryEntryInUseError",
    "DispatcherForbiddenError",
    "DispatcherUnauthorizedError",
    "DriverNotFoundError",
    "DriverPhoneTakenError",
    "ErrorCode",
    "InfrastructureDatabaseUnavailableError",
    "InfrastructureRedisUnavailableError",
    "MediaInUseError",
    "MediaNotFoundError",
    "MediaStorageUnavailableError",
    "MediaTooLargeError",
    "MediaUnsupportedTypeError",
    "NoSeatsAvailableError",
    "RequestInvalidError",
    "RouteHasNoStopsError",
    "RouteHasTripsError",
    "RouteNameTakenError",
    "RouteNotFoundError",
    "SmsDeliveryFailedError",
    "SmsProviderNotConfiguredError",
    "StopNotFoundError",
    "TripCannotCancelError",
    "TripCannotUpdateError",
    "TripHasBookingsError",
    "TripNotBookableError",
    "TripNotFoundError",
    "TripValidationError",
    "TripVersionConflictError",
    "VehicleNotFoundError",
    "VehiclePlateTakenError",
    "VerificationAttemptsExhaustedError",
    "VerificationCodeExpiredError",
    "VerificationCodeInvalidError",
    "VerificationPhoneInvalidError",
    "VerificationSendLimitReachedError",
    "VerificationTooSoonError",
    "is_database_unavailable",
]
