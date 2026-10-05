"""Sessions that keep a passenger signed in between visits."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, Index, String, Uuid
from sqlmodel import Column, DateTime, Field, func

from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.constants import (
    IP_ADDRESS_MAX_LENGTH,
    TOKEN_MAX_LENGTH,
    USER_AGENT_MAX_LENGTH,
)


class CustomerSession(BaseModel, table=True):
    """One signed-in device of one passenger.

    Only ``token_hash`` is stored; the token itself exists once, in the reply that created it.
    Unlike a six-digit code there is no search space to walk here — the token is 256 bits of
    randomness — so a plain digest is enough and a pepper would protect nothing.

    A session is deleted, never flagged revoked. What the passenger did is already in
    `booking` and in `audit_log`; keeping a second, partial history of when they signed out
    would add a place to ask and a place to disagree.

    ``user_agent`` and ``ip_address`` are here for the person, not for the check: the only
    thing that makes a list of active sessions readable is being able to tell which of five
    rows is the phone in your hand. Nothing authorises against them — a session that moves
    between home wifi and a mobile network is the ordinary case, not a theft.
    """

    __tablename__ = "customer_session"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        Index("uq_customer_sessions_token_hash", "token_hash", unique=True),
        # The two questions asked of this table besides "whose token is this": everything of
        # one passenger, for signing out everywhere, and what of theirs has already expired.
        Index("ix_customer_sessions_customer_expires", "customer_id", "expires_at"),
    )

    customer_session_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    customer_id: UUID = Field(
        sa_column=Column(
            Uuid(as_uuid=True),
            ForeignKey("customer.customer_id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    token_hash: str = Field(sa_column=Column(String(length=TOKEN_MAX_LENGTH), nullable=False))
    user_agent: str | None = Field(
        default=None,
        sa_column=Column(String(length=USER_AGENT_MAX_LENGTH), nullable=True),
    )
    ip_address: str | None = Field(
        default=None,
        sa_column=Column(String(length=IP_ADDRESS_MAX_LENGTH), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
