"""Typed results of the phone-verification handshake."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class VerificationModel(BaseModel):
    """Strict immutable base for verification contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SentCodeDTO(VerificationModel):
    """What the caller learns once a code is on its way.

    Two deadlines, and — when the transport permits it — the code itself. On the console
    transport handing it back costs nothing: the code is already readable in the log, and
    anyone who can reach this API in that state owns every number anyway. On a transport that
    really delivers it is a hole, opened deliberately by `SMS_ECHO_CODE` while a real
    send is being checked out, and closed by turning that flag off.

    Either way the answer comes from the transport (`SmsService.echoes_the_code`), so the use
    case has one place to ask and the API has none: no endpoint decides on its own to show a
    code it should not.
    """

    expires_at: datetime = Field(description="When the sent code stops being accepted")
    resend_available_at: datetime = Field(description="When a new code may be requested for this number")
    code: str | None = Field(
        default=None,
        description=(
            "The code itself, echoed back only while the transport permits it: always on the "
            "console transport, and on a real one only while it is deliberately being checked "
            "out. Null on a delivering transport otherwise."
        ),
    )


class ConfirmedPhoneDTO(VerificationModel):
    """Proof that one phone number answered its code."""

    verification_id: UUID = Field(description="Single-use proof to present when booking or signing in")
    phone: str = Field(description="The confirmed number as every screen shows it: +7 999 123-45-67")
    expires_at: datetime = Field(description="When the proof can no longer be spent")
