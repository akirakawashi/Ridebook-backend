"""Registry of the drivers a carrier runs its trips with."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Index, String, Uuid
from sqlmodel import Column, DateTime, Field, func

from backend.application.types.constants import (
    CONTENT_LINK_MAX_LENGTH,
    CONTENT_TEXT_MAX_LENGTH,
    CONTENT_TITLE_MAX_LENGTH,
    PERSON_NAME_MAX_LENGTH,
    PHONE_MAX_LENGTH,
)
from backend.infrastructure.database.base import BaseModel
from backend.infrastructure.database.types.constants import NAME_KEY_MAX_LENGTH


class Driver(BaseModel, table=True):
    """One person a trip can be run by, and the number its passengers are given.

    The phone lives here and only here. A trip never copies it: the passenger needs to reach
    whoever is driving today, so reassigning a run to another driver has to change the number
    on the page by itself — the same reason the vehicle's plate is read live rather than
    frozen at the moment of purchase.

    ``phone_key`` is the comparison form of ``phone`` (see `types.phones`) and carries the
    uniqueness constraint: a person has no natural key, but two drivers cannot share a mobile,
    so it is the key that keeps the same human from being entered twice. ``name_key`` is the
    folded full name, used for search and for ordering the list — namesakes are allowed.
    """

    __tablename__ = "driver"  # pyrefly: ignore[bad-override]
    __table_args__ = (
        Index("uq_drivers_phone_key", "phone_key", unique=True),
        Index("ix_drivers_archived_name_key", "is_archived", "name_key"),
    )

    driver_id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(Uuid(as_uuid=True), primary_key=True, nullable=False),
    )
    last_name: str = Field(sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False))
    first_name: str = Field(sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False))
    middle_name: str = Field(
        default="", sa_column=Column(String(length=PERSON_NAME_MAX_LENGTH), nullable=False)
    )
    name_key: str = Field(sa_column=Column(String(length=NAME_KEY_MAX_LENGTH), nullable=False))
    phone: str = Field(sa_column=Column(String(length=PHONE_MAX_LENGTH), nullable=False))
    phone_key: str = Field(sa_column=Column(String(length=PHONE_MAX_LENGTH), nullable=False))
    role: str = Field(default="", sa_column=Column(String(length=CONTENT_TITLE_MAX_LENGTH), nullable=False))
    experience: str = Field(
        default="", sa_column=Column(String(length=CONTENT_TEXT_MAX_LENGTH), nullable=False)
    )
    photo: str | None = Field(
        default=None, sa_column=Column(String(length=CONTENT_LINK_MAX_LENGTH), nullable=True)
    )
    is_public: bool = Field(default=False, sa_column=Column(Boolean(), nullable=False))
    is_archived: bool = Field(default=False, sa_column=Column(Boolean(), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        ),
    )
