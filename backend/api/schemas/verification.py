"""Phone-verification request schemas."""

from pydantic import BaseModel, Field

from backend.application.types.constants import PHONE_MAX_LENGTH, VERIFICATION_CODE_LENGTH


class VerificationCodeRequestDTO(BaseModel):
    """Ask for a verification code to be sent to one phone number."""

    phone: str = Field(
        min_length=1,
        max_length=PHONE_MAX_LENGTH,
        description="Russian phone number in any written form: +7, 8, or ten digits",
    )


class VerificationConfirmRequestDTO(BaseModel):
    """Present the code that arrived, together with the number it was sent to."""

    phone: str = Field(
        min_length=1,
        max_length=PHONE_MAX_LENGTH,
        description="The same number the code was requested for",
    )
    code: str = Field(
        min_length=VERIFICATION_CODE_LENGTH,
        max_length=VERIFICATION_CODE_LENGTH,
        pattern=r"^\d+$",
        description="Digits from the message, leading zeros included",
    )
