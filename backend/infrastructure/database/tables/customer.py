"""Accounts of the people who book seats."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Index, String, Uuid
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import PERSON_NAME_MAX_LENGTH, PHONE_MAX_LENGTH
from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.constants import NAME_KEY_MAX_LENGTH


class Customer(BaseModel, table=True):
    """One person who books, identified by the phone number they answered a code on.

    ``phone_key`` is the identity and carries the uniqueness constraint. A passenger has no
    natural key and no password: the number is what a code was sent to, so it is both the
    login and the thing that stops one person from becoming two accounts after typing their
    number differently. It is folded by the same rule as a driver's (see `types.phones`),
    because a number written three ways is one number for everyone in this system.

    ``name_key`` is the folded full name, used by the dispatcher's search. Namesakes are
    allowed — two people may share a name, they cannot share a mobile.

    Unlike a driver, a customer has no "as typed" number to keep next to the key. Nothing here
    ever sees what they typed: the account is opened for the number that answered a code, and
    a proof carries only the folded form. Screens render it with `types.phones.format_phone`,
    so a second column would be that function's result frozen into a row.
    """

    __tablename__ = "customer"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        Index("uq_customers_phone_key", "phone_key", unique=True),
        Index(
            "ix_customers_name_key_trgm",
            "name_key",
            postgresql_using="gin",
            postgresql_ops={"name_key": "gin_trgm_ops"},
        ),
        Index(
            "ix_customers_phone_key_trgm",
            "phone_key",
            postgresql_using="gin",
            postgresql_ops={"phone_key": "gin_trgm_ops"},
        ),
    )

    customer_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    last_name: str = Field(sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False))
    first_name: str = Field(sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False))
    middle_name: str = Field(
        default="", sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False)
    )
    name_key: str = Field(sa_column=Column(String(length=NAME_KEY_MAX_LENGTH), nullable=False))
    phone_key: str = Field(sa_column=Column(String(length=PHONE_MAX_LENGTH), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
