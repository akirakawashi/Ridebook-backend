"""Typed contracts for passenger sessions and the personal page."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SessionModel(BaseModel):
    """Strict immutable base for session contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ClientContextDTO(SessionModel):
    """What the browser said about itself, carried to whoever stores it.

    A value object rather than the request itself: the use case needs two strings, and handing
    it the whole request would let the application layer start reading headers.
    """

    user_agent: str | None = Field(default=None, description="Browser's User-Agent, as sent")
    ip_address: str | None = Field(
        default=None, description="Address this service accepted the connection from"
    )


class CustomerProfileDTO(SessionModel):
    """Who the caller is, as their own page shows them."""

    customer_id: UUID
    last_name: str
    first_name: str
    middle_name: str
    full_name: str
    phone: str
    created_at: datetime


class SessionOpenedDTO(SessionModel):
    """A freshly issued session.

    ``token`` appears here and nowhere else, ever: the database keeps only its digest, so this
    reply is the single moment the value exists in a form anyone can send back.
    """

    token: str = Field(description="Send as: Authorization: Bearer <token>")
    expires_at: datetime = Field(description="When the session dies if the passenger never returns")
    customer: CustomerProfileDTO
