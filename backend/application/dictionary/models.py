"""Typed contracts for the city and stop dictionary."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.application.errors import RequestInvalidError
from backend.application.types.constants import POINT_MAX_LENGTH


class DictionaryModel(BaseModel):
    """Strict immutable base for dictionary contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CityRecordDTO(DictionaryModel):
    """One city as shown to the dispatcher."""

    city_id: UUID
    name: str
    stop_count: int
    in_use: bool = Field(description="Some trip or route stands on this city, so it cannot be deleted")


class CityListResultDTO(DictionaryModel):
    """One page of the city dictionary."""

    items: tuple[CityRecordDTO, ...]
    total: int
    limit: int
    offset: int


class StopRecordDTO(DictionaryModel):
    """One stop of a city as shown to the dispatcher."""

    stop_id: UUID
    city_id: UUID
    name: str
    in_use: bool = Field(description="Some trip or route stands on this stop, so it cannot be deleted")


class CityStopsResultDTO(DictionaryModel):
    """Every stop of one city."""

    city: CityRecordDTO
    items: tuple[StopRecordDTO, ...]


class DictionaryNameCommandDTO(DictionaryModel):
    """A dictionary entry name typed by the dispatcher, on adding or on renaming."""

    name: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Name of the dictionary entry")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Reject blank names and collapse surrounding whitespace."""
        normalized = value.strip()
        if not normalized:
            raise RequestInvalidError(message="название не может быть пустым")
        return normalized
