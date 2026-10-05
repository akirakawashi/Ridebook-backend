"""Typed contracts for passenger accounts."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.application.errors import RequestInvalidError
from backend.application.types.constants import PERSON_NAME_MAX_LENGTH


class CustomerModel(BaseModel):
    """Strict immutable base for customer contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CustomerNameDTO(CustomerModel):
    """The name parts a passenger gives when they first book.

    Surname and given name are required; the patronymic is asked for and not demanded, the
    same way a driver's is. It is what tells two Ivanovs apart on a boarding list, so the
    form asks for it plainly — but a passenger who has none cannot invent one, and a contract
    that refuses them is a door they can never walk through.
    """

    last_name: str = Field(min_length=1, max_length=PERSON_NAME_MAX_LENGTH, description="Surname")
    first_name: str = Field(min_length=1, max_length=PERSON_NAME_MAX_LENGTH, description="Given name")
    middle_name: str = Field(
        default="",
        max_length=PERSON_NAME_MAX_LENGTH,
        description="Patronymic; optional, because not everyone has one",
    )

    @model_validator(mode="after")
    def validate_content(self) -> "CustomerNameDTO":
        """Refuse a name made of spaces, which passes a length check and means nothing."""
        if not self.last_name.strip() or not self.first_name.strip():
            raise RequestInvalidError(message="фамилия и имя не могут быть пустыми")
        return self
