"""Passenger sign-in, sign-out and the personal page."""

from http import HTTPStatus
from typing import Annotated

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends

from backend.api.dependencies.customer import require_customer, session_token
from backend.api.error_responses import build_error_responses
from backend.api.request_meta import client_context
from backend.api.schemas.sessions import SessionCreateRequestDTO
from backend.application.errors import (
    CustomerNotRegisteredError,
    CustomerUnauthorizedError,
    VerificationCodeExpiredError,
)
from backend.application.sessions import (
    ClientContextDTO,
    CustomerProfileDTO,
    CustomerSessionService,
    SessionOpenedDTO,
)

router = APIRouter(route_class=DishkaRoute, tags=["sessions"])

_open_errors = build_error_responses(VerificationCodeExpiredError, CustomerNotRegisteredError)
_signed_in_errors = build_error_responses(CustomerUnauthorizedError)

CurrentCustomer = Annotated[CustomerProfileDTO, Depends(require_customer)]
CurrentToken = Annotated[str, Depends(session_token)]
CallerContext = Annotated[ClientContextDTO, Depends(client_context)]


@router.post(
    "/sessions",
    response_model=SessionOpenedDTO,
    status_code=HTTPStatus.CREATED,
    responses=_open_errors,
    summary="Sign in with a confirmed phone",
)
async def open_session(
    body: SessionCreateRequestDTO,
    service: FromDishka[CustomerSessionService],
    client: CallerContext,
) -> SessionOpenedDTO:
    """Sign in the confirmed number, opening an account for it when a name is supplied."""
    return await service.open(body.verification_id, body.customer, client)


@router.delete(
    "/sessions",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_customer)],
    responses=_signed_in_errors,
    summary="Sign out this device",
)
async def close_session(service: FromDishka[CustomerSessionService], token: CurrentToken) -> None:
    """Sign out the device this request came from."""
    await service.close(token)


@router.delete(
    "/sessions/all",
    status_code=HTTPStatus.NO_CONTENT,
    responses=_signed_in_errors,
    summary="Sign out everywhere",
)
async def close_all_sessions(service: FromDishka[CustomerSessionService], customer: CurrentCustomer) -> None:
    """Sign out every device of this passenger, this one included."""
    await service.close_all(customer.customer_id)


@router.get(
    "/me",
    response_model=CustomerProfileDTO,
    responses=_signed_in_errors,
    summary="Who is signed in",
)
async def read_me(customer: CurrentCustomer) -> CustomerProfileDTO:
    """Return the account behind the current session."""
    return customer
