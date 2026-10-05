"""Typed contracts for the vehicle registry."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.application.errors import RequestInvalidError
from backend.application.types.constants import (
    CONTENT_LINK_MAX_LENGTH,
    CONTENT_TEXT_MAX_LENGTH,
    PLATE_MAX_LENGTH,
    POINT_MAX_LENGTH,
    SEATS_MAX_COUNT,
    VEHICLE_PHOTOS_MAX_COUNT,
)
from backend.application.types.links import media_link
from backend.application.vehicles.plates import normalize_plate


class VehicleModel(BaseModel):
    """Strict immutable base for vehicle contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class VehicleDefinitionDTO(VehicleModel):
    """Complete editable content of one vehicle."""

    name: str = Field(
        min_length=1,
        max_length=POINT_MAX_LENGTH,
        description="Make and model as a passenger would recognise it, e.g. «Mercedes-Benz Viano»",
    )
    description: str = Field(
        default="", max_length=CONTENT_TEXT_MAX_LENGTH, description="Free text for the site"
    )
    plate: str = Field(
        min_length=1, max_length=PLATE_MAX_LENGTH, description="Registration number as written"
    )
    seats: int = Field(
        ge=1,
        le=SEATS_MAX_COUNT,
        description="Sellable capacity offered to a trip that picks this vehicle",
    )
    photos: tuple[str, ...] = Field(
        default=(),
        max_length=VEHICLE_PHOTOS_MAX_COUNT,
        description="Photos in the order the site pages through them; the first one is the cover",
    )
    is_public: bool = Field(default=True, description="Show this vehicle in the fleet on the About page")

    @field_validator("photos")
    @classmethod
    def validate_photos(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Drop blanks, refuse links whose scheme could execute, and keep each photo once.

        Duplicates are an editing slip rather than an intent: the same shot twice in a row
        reads as a broken gallery, and paging past it looks like the arrows are stuck.
        """
        photos: list[str] = []
        for item in value:
            normalized = media_link(item)
            if normalized is None:
                continue
            if len(normalized) > CONTENT_LINK_MAX_LENGTH:
                raise RequestInvalidError(
                    message=f"ссылка на фото длиннее {CONTENT_LINK_MAX_LENGTH} символов"
                )
            if normalized not in photos:
                photos.append(normalized)
        return tuple(photos)

    @model_validator(mode="after")
    def validate_content(self) -> "VehicleDefinitionDTO":
        """Require a named vehicle whose plate carries at least one usable character."""
        if not self.name.strip():
            raise RequestInvalidError(message="название транспортного средства не может быть пустым")
        if not normalize_plate(self.plate):
            raise RequestInvalidError(message="госномер не может состоять из одних разделителей")
        return self


class VehicleResultDTO(VehicleModel):
    """One registry entry as shown to the dispatcher."""

    vehicle_id: UUID
    name: str
    description: str
    plate: str
    seats: int
    photos: tuple[str, ...]
    is_public: bool
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class VehicleListResultDTO(VehicleModel):
    """A page of registry entries."""

    items: tuple[VehicleResultDTO, ...]
    total: int
    limit: int
    offset: int


class VehicleIdentity(Protocol):
    """Anything that can name a vehicle: a registry row, or a joined listing row.

    Structural on purpose, the way `trips.inventory` accepts a `SeatInterval`: the ORM entity
    satisfies it without this module importing the database layer at all. Declared as
    read-only properties rather than attributes so a frozen dataclass fits too — reading is
    all this contract ever needs.
    """

    @property
    def vehicle_id(self) -> UUID:
        """Registry id of the vehicle."""

    @property
    def name(self) -> str:
        """Make and model as a passenger would recognise it."""

    @property
    def plate(self) -> str:
        """Registration number as entered."""


class VehicleCard(VehicleIdentity, Protocol):
    """A vehicle whose photos are already loaded, not just its name and plate.

    Split from `VehicleIdentity` rather than folded into it: listings rebuild the vehicle
    from joined columns, and that row genuinely has no photos to give. Two protocols keep
    which callers can offer a cover an answer of the type system instead of a `getattr`.
    """

    @property
    def photos(self) -> Sequence[str]:
        """Gallery in display order; the first one is the cover."""


class VehiclePublicDTO(VehicleModel):
    """What a passenger is told about the vehicle waiting for them.

    Deliberately narrower than the registry entry: the site shows what identifies the bus at
    the stop, not the operator's own notes about it.
    """

    vehicle_id: UUID
    name: str
    plate: str
    photos: tuple[str, ...] = Field(
        default=(),
        description=(
            "Photos in gallery order, so the bus is recognised at the stop and not only "
            "read off its plate. Empty in listings: twenty cards' worth of unresized "
            "phone photos is the end of the search page, not a nicer one"
        ),
    )

    @classmethod
    def of(cls, vehicle: VehicleIdentity | None) -> "VehiclePublicDTO | None":
        """Reduce anything that names a vehicle to what identifies it at the stop."""
        if vehicle is None:
            return None
        return cls(vehicle_id=vehicle.vehicle_id, name=vehicle.name, plate=vehicle.plate)

    @classmethod
    def with_photos(cls, vehicle: VehicleCard | None) -> "VehiclePublicDTO | None":
        """Reduce it the same way, plus the gallery — for screens showing one trip at a time.

        Not gated on `is_public`: that flag decides who appears in the fleet on the About page,
        while this is the bus actually coming for this passenger. The plate is already
        shown regardless of it, and a photo answers the same question — which one is mine.
        """
        if vehicle is None:
            return None
        return cls(
            vehicle_id=vehicle.vehicle_id,
            name=vehicle.name,
            plate=vehicle.plate,
            photos=tuple(vehicle.photos),
        )


class VehicleShowcaseDTO(VehicleModel):
    """One vehicle as the About page shows it: what it is, not how it is dispatched."""

    vehicle_id: UUID
    name: str
    description: str
    seats: int
    photos: tuple[str, ...]


class VehicleShowcaseListDTO(VehicleModel):
    """The fleet a carrier chose to show on its site."""

    items: tuple[VehicleShowcaseDTO, ...]


class VehicleCreateCommandDTO(VehicleModel):
    """Validated registry creation input."""

    definition: VehicleDefinitionDTO


class VehicleUpdateCommandDTO(VehicleModel):
    """Whole-content replacement of one registry entry."""

    definition: VehicleDefinitionDTO
