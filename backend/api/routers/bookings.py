"""Booking endpoints: passenger flows and dispatcher oversight."""

from datetime import datetime
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Header, Query

from backend.api.dependencies.customer import optional_customer, require_customer
from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.api.schemas.bookings import BookingCreateRequestDTO
from backend.application.bookings import (
    AdminBookingListResultDTO,
    BookingCreateCommandDTO,
    BookingResultDTO,
    BookingService,
    BookingSummaryDTO,
    CustomerBookingListResultDTO,
)
from backend.application.errors import (
    BookingCannotCancelError,
    BookingIdempotencyConflictError,
    BookingIdentityAmbiguousError,
    BookingInvalidIntervalError,
    BookingNotFoundError,
    BookingPriceChangedError,
    CustomerUnauthorizedError,
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    NoSeatsAvailableError,
    TripNotBookableError,
    TripNotFoundError,
    VerificationCodeExpiredError,
)
from backend.application.sessions import CustomerProfileDTO
from backend.application.types.constants import (
    IDEMPOTENCY_KEY_MAX_LENGTH,
    IDEMPOTENCY_KEY_MIN_LENGTH,
    SEARCH_QUERY_MAX_LENGTH,
)
from backend.application.types.enums import BookingStatus, PaymentStatus

router = APIRouter(route_class=DishkaRoute, tags=["bookings"])

_create_errors = build_error_responses(
    TripNotFoundError,
    TripNotBookableError,
    NoSeatsAvailableError,
    BookingInvalidIntervalError,
    BookingPriceChangedError,
    BookingIdempotencyConflictError,
    BookingIdentityAmbiguousError,
    CustomerUnauthorizedError,
    VerificationCodeExpiredError,
)
# Comes back with the payment endpoint: build_error_responses(BookingNotFoundError,
# BookingNotPayableError)
_my_bookings_errors = build_error_responses(CustomerUnauthorizedError)
_my_cancel_errors = build_error_responses(
    CustomerUnauthorizedError,
    BookingNotFoundError,
    BookingCannotCancelError,
)
_dispatcher_auth_errors = (DispatcherUnauthorizedError, DispatcherForbiddenError)

CurrentCustomer = Annotated[CustomerProfileDTO, Depends(require_customer)]
MaybeCustomer = Annotated[CustomerProfileDTO | None, Depends(optional_customer)]

MY_BOOKINGS_DEFAULT_LIMIT = 20
MY_BOOKINGS_MAX_LIMIT = 100
_list_trip_bookings_errors = build_error_responses(*_dispatcher_auth_errors, TripNotFoundError)
_dispatcher_cancel_errors = build_error_responses(
    *_dispatcher_auth_errors,
    BookingNotFoundError,
    BookingCannotCancelError,
)

ADMIN_BOOKINGS_DEFAULT_LIMIT = 25
ADMIN_BOOKINGS_MAX_LIMIT = 100


@router.post(
    "/bookings",
    response_model=BookingSummaryDTO,
    responses=_create_errors,
    summary="Create a booking",
)
async def create_booking(
    body: BookingCreateRequestDTO,
    service: FromDishka[BookingService],
    customer: MaybeCustomer,
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=IDEMPOTENCY_KEY_MIN_LENGTH,
            max_length=IDEMPOTENCY_KEY_MAX_LENGTH,
            description="Stable client-generated key for safe retries",
        ),
    ],
) -> BookingSummaryDTO:
    """Create a confirmed booking, for a session or for a confirmed phone."""
    return await service.create(
        BookingCreateCommandDTO(
            trip_id=body.trip_id,
            from_stop_id=body.from_stop_id,
            to_stop_id=body.to_stop_id,
            customer_id=customer.customer_id if customer is not None else None,
            verification_id=body.verification_id,
            customer=body.customer,
            seats_count=body.seats_count,
            expected_unit_price=body.expected_unit_price,
            expected_price_revision=body.expected_price_revision,
            idempotency_key=idempotency_key,
        ),
    )


# There is no payment endpoint here until an acquirer is connected.
#
# There used to be `POST /bookings/{booking_id}/pay` — a mock payment that took no money and
# marked the booking paid. With no provider behind it, every call leaves a false "paid" in the
# passenger's account, and they arrive at the stop and pay the driver a second time. Hiding the
# button was not enough: the address is known from outside and was called without a session.
#
# When a provider arrives, bring the endpoint back together with its tests — both are side by
# side in the git history — and switch `ONLINE_PAYMENT_ENABLED` on in the frontend. Being
# unauthenticated was deliberate: this is where the acquirer's callback lands, and a callback
# proves itself by the provider's signature rather than by the passenger's session.
# `BookingService.pay` stays where it is, waiting for it.


@router.get(
    "/me/bookings",
    response_model=CustomerBookingListResultDTO,
    responses=_my_bookings_errors,
    summary="List my bookings",
)
async def list_my_bookings(
    service: FromDishka[BookingService],
    customer: CurrentCustomer,
    limit: Annotated[int, Query(ge=1, le=MY_BOOKINGS_MAX_LIMIT)] = MY_BOOKINGS_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CustomerBookingListResultDTO:
    """Return the caller's own bookings, newest first."""
    return await service.list_for_customer(customer.customer_id, limit=limit, offset=offset)


@router.post(
    "/me/bookings/{booking_id}/cancel",
    status_code=HTTPStatus.NO_CONTENT,
    responses=_my_cancel_errors,
    summary="Cancel my booking",
)
async def cancel_my_booking(
    booking_id: UUID,
    service: FromDishka[BookingService],
    customer: CurrentCustomer,
) -> None:
    """Cancel one of the caller's own bookings."""
    await service.cancel_by_customer(customer.customer_id, booking_id)


@router.get(
    "/admin/bookings",
    response_model=AdminBookingListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=build_error_responses(*_dispatcher_auth_errors),
    summary="List all bookings (dispatcher)",
)
async def list_all_bookings(  # noqa: PLR0917 — FastAPI exposes independent query filters explicitly
    service: FromDishka[BookingService],
    limit: Annotated[int, Query(ge=1, le=ADMIN_BOOKINGS_MAX_LIMIT)] = ADMIN_BOOKINGS_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    query: Annotated[str | None, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH)] = None,
    status: BookingStatus | None = None,
    payment_status: PaymentStatus | None = None,
    trip_id: UUID | None = None,
    departure_from: Annotated[
        datetime | None, Query(description="The trip departs at or after this moment")
    ] = None,
    departure_to: Annotated[
        datetime | None,
        Query(description="The trip departs strictly before this moment, so a day is [00:00, 00:00)"),
    ] = None,
) -> AdminBookingListResultDTO:
    """Return a filtered, paginated booking list with trip route context."""
    return await service.list_all(
        limit=limit,
        offset=offset,
        query=query,
        status=status,
        payment_status=payment_status,
        trip_id=trip_id,
        departure_from=departure_from,
        departure_to=departure_to,
    )


@router.get(
    "/admin/trips/{trip_id}/bookings",
    response_model=list[BookingResultDTO],
    dependencies=[Depends(require_dispatcher)],
    responses=_list_trip_bookings_errors,
    summary="List bookings of a trip (dispatcher)",
)
async def list_trip_bookings(
    trip_id: UUID, service: FromDishka[BookingService]
) -> tuple[BookingResultDTO, ...]:
    """Return all bookings of a trip for the dispatcher."""
    return await service.list_for_trip(trip_id)


@router.post(
    "/admin/bookings/{booking_id}/cancel",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_dispatcher_cancel_errors,
    summary="Cancel a passenger booking (dispatcher)",
)
async def dispatcher_cancel_booking(booking_id: UUID, service: FromDishka[BookingService]) -> None:
    """Cancel a passenger booking by id (dispatcher)."""
    await service.cancel_by_dispatcher(booking_id)
