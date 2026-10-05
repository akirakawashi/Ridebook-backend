"""Typed contracts for the driver registry."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.application.errors import RequestInvalidError
from backend.application.types.constants import (
    CONTENT_LINK_MAX_LENGTH,
    CONTENT_TEXT_MAX_LENGTH,
    CONTENT_TITLE_MAX_LENGTH,
    PERSON_NAME_MAX_LENGTH,
    PHONE_MAX_LENGTH,
)
from backend.application.types.links import media_link
from backend.application.types.naming import full_name
from backend.application.types.phones import normalize_phone


class DriverModel(BaseModel):
    """Strict immutable base for driver contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class DriverDefinitionDTO(DriverModel):
    """Complete editable content of one driver."""

    last_name: str = Field(min_length=1, max_length=PERSON_NAME_MAX_LENGTH, description="Surname")
    first_name: str = Field(min_length=1, max_length=PERSON_NAME_MAX_LENGTH, description="Given name")
    middle_name: str = Field(
        default="",
        max_length=PERSON_NAME_MAX_LENGTH,
        description="Patronymic; optional, because not everyone has one",
    )
    phone: str = Field(
        min_length=1,
        max_length=PHONE_MAX_LENGTH,
        description="Mobile as written; the passenger of every trip this driver runs is shown it",
    )
    role: str = Field(
        default="",
        max_length=CONTENT_TITLE_MAX_LENGTH,
        description="What this person does for the carrier, as the About page prints it",
    )
    experience: str = Field(
        default="",
        max_length=CONTENT_TEXT_MAX_LENGTH,
        description="Free text about their years behind the wheel; shown to passengers as written",
    )
    photo: str | None = Field(
        default=None,
        max_length=CONTENT_LINK_MAX_LENGTH,
        description="Portrait shown next to the vehicle on the trip and booking pages",
    )
    is_public: bool = Field(
        default=False,
        description=(
            "Show this driver in the team on the About page. Off by default, unlike a "
            "vehicle: a bus is presentable the moment it is entered, a person is not — the "
            "portrait and the years behind the wheel arrive later, and until they do there "
            "is nothing to publish"
        ),
    )

    _check_photo = field_validator("photo")(media_link)

    @model_validator(mode="after")
    def validate_content(self) -> "DriverDefinitionDTO":
        """Require a named driver whose phone can actually be dialled."""
        if not self.last_name.strip() or not self.first_name.strip():
            raise RequestInvalidError(message="фамилия и имя водителя не могут быть пустыми")
        if not normalize_phone(self.phone):
            raise RequestInvalidError(message="телефон должен быть российским номером: +7, 8 или десять цифр")
        return self


class DriverResultDTO(DriverModel):
    """One registry entry as shown to the dispatcher."""

    driver_id: UUID
    last_name: str
    first_name: str
    middle_name: str
    full_name: str
    phone: str
    role: str
    experience: str
    photo: str | None
    is_public: bool
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class DriverListResultDTO(DriverModel):
    """A page of registry entries."""

    items: tuple[DriverResultDTO, ...]
    total: int
    limit: int
    offset: int


class DriverIdentity(Protocol):
    """Anything that can name a driver and be phoned: a registry row, or a joined listing row.

    Structural on purpose, the way `vehicles.models.VehicleIdentity` is: the ORM entity
    satisfies it without this module importing the database layer at all.

    Split from `DriverCard` for the same reason `VehicleIdentity` is split from `VehicleCard`:
    a dispatcher listing rebuilds the person from joined columns, and dragging the role, the
    years behind the wheel and the portrait through six levels of CTE to print a surname
    would be paying for what nobody reads there.
    """

    @property
    def driver_id(self) -> UUID:
        """Registry id of the driver."""

    @property
    def last_name(self) -> str:
        """Surname."""

    @property
    def first_name(self) -> str:
        """Given name."""

    @property
    def middle_name(self) -> str:
        """Patronymic, empty when there is none."""

    @property
    def phone(self) -> str:
        """Mobile as entered."""


class DriverCard(DriverIdentity, Protocol):
    """A driver whose card is loaded whole, not just their name and number."""

    @property
    def role(self) -> str:
        """What this person does for the carrier."""

    @property
    def experience(self) -> str:
        """Free text about their years behind the wheel."""

    @property
    def photo(self) -> str | None:
        """Portrait, when one was uploaded."""


class DriverPublicDTO(DriverModel):
    """What a passenger is told about the driver of their trip.

    The phone is part of it by design: it is read off the driver every time the page is
    opened, never copied onto the trip, so reassigning the run to someone else changes the
    number the passenger sees with nothing to update.
    """

    driver_id: UUID
    full_name: str
    phone: str
    role: str = ""
    experience: str = ""
    photo: str | None = None

    @classmethod
    def of(cls, driver: DriverIdentity | None) -> "DriverPublicDTO | None":
        """Reduce anything that names a driver to who it is and how to reach them.

        The name is folded by the same helper as everywhere else rather than concatenated in
        SQL: one spelling of how a full name reads is the whole point of having the helper.
        """
        if driver is None:
            return None
        return cls(
            driver_id=driver.driver_id,
            full_name=full_name(driver.last_name, driver.first_name, driver.middle_name),
            phone=driver.phone,
        )

    @classmethod
    def with_profile(cls, driver: DriverCard | None) -> "DriverPublicDTO | None":
        """Reduce it the same way, plus what the card shows — for screens opening one person.

        Split from `of` the way `VehiclePublicDTO.with_photos` is split from its `of`: a
        listing rebuilds the person from joined columns and genuinely has no role, years or
        portrait to give, and two constructors let the type system say so.
        """
        if driver is None:
            return None
        return cls(
            driver_id=driver.driver_id,
            full_name=full_name(driver.last_name, driver.first_name, driver.middle_name),
            phone=driver.phone,
            role=driver.role,
            experience=driver.experience,
            photo=driver.photo,
        )


class DriverShowcaseDTO(DriverModel):
    """One driver as the About page shows them: who works here, not how they are dispatched.

    A twin of `VehicleShowcaseDTO`, and for the same reason: the page used to keep its own
    hand-typed list of people, so the same driver existed twice and the two copies drifted —
    someone who left stayed on the page until a human remembered to delete them.
    """

    driver_id: UUID
    full_name: str
    role: str
    experience: str
    phone: str
    photo: str | None = None


class DriverShowcaseListDTO(DriverModel):
    """The team the site shows."""

    items: tuple[DriverShowcaseDTO, ...]


class DriverCreateCommandDTO(DriverModel):
    """Validated registry creation input."""

    definition: DriverDefinitionDTO


class DriverUpdateCommandDTO(DriverModel):
    """Whole-content replacement of one registry entry."""

    definition: DriverDefinitionDTO
