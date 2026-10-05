"""Session request schemas."""

from uuid import UUID

from pydantic import BaseModel, Field

from backend.application.customers import CustomerNameDTO


class SessionCreateRequestDTO(BaseModel):
    """Sign in with a phone that has just answered its code."""

    verification_id: UUID = Field(
        description="Proof that the phone answered its code, from /verification/codes/confirm",
    )
    customer: CustomerNameDTO | None = Field(
        default=None,
        description=(
            "Full name, required only the first time this number signs in. Send it after a "
            "CUSTOMER_NOT_REGISTERED refusal, reusing the same verification_id"
        ),
    )
