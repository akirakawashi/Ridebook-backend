"""Phone-verification endpoints: ask for a code, then prove you received it."""

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from backend.api.error_responses import build_error_responses
from backend.api.schemas.verification import VerificationCodeRequestDTO, VerificationConfirmRequestDTO
from backend.application.errors import (
    SmsDeliveryFailedError,
    SmsProviderNotConfiguredError,
    VerificationAttemptsExhaustedError,
    VerificationCodeExpiredError,
    VerificationCodeInvalidError,
    VerificationPhoneInvalidError,
    VerificationSendLimitReachedError,
    VerificationTooSoonError,
)
from backend.application.verification import ConfirmedPhoneDTO, SentCodeDTO, VerificationService

router = APIRouter(route_class=DishkaRoute, tags=["verification"])

_send_errors = build_error_responses(
    VerificationPhoneInvalidError,
    VerificationTooSoonError,
    VerificationSendLimitReachedError,
    SmsProviderNotConfiguredError,
    SmsDeliveryFailedError,
)
_confirm_errors = build_error_responses(
    VerificationPhoneInvalidError,
    VerificationCodeInvalidError,
    VerificationCodeExpiredError,
    VerificationAttemptsExhaustedError,
)


@router.post(
    "/verification/codes",
    response_model=SentCodeDTO,
    responses=_send_errors,
    summary="Send a verification code to a phone",
)
async def send_verification_code(
    body: VerificationCodeRequestDTO,
    service: FromDishka[VerificationService],
) -> SentCodeDTO:
    """Send one code and report when it expires and when another may be asked for."""
    return await service.send_code(body.phone)


@router.post(
    "/verification/codes/confirm",
    response_model=ConfirmedPhoneDTO,
    responses=_confirm_errors,
    summary="Confirm a phone with the code that was sent",
)
async def confirm_verification_code(
    body: VerificationConfirmRequestDTO,
    service: FromDishka[VerificationService],
) -> ConfirmedPhoneDTO:
    """Check the entered code and return a single-use proof that the number answered."""
    return await service.confirm(body.phone, body.code)
