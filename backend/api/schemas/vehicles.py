"""Vehicle-registry request schemas."""

from pydantic import BaseModel, Field

from backend.application.vehicles import VehicleDefinitionDTO


class VehicleCreateRequestDTO(BaseModel):
    """Add one vehicle to the registry."""

    definition: VehicleDefinitionDTO = Field(description="Complete content of the new vehicle")


class VehicleUpdateRequestDTO(BaseModel):
    """Replace one vehicle's content."""

    definition: VehicleDefinitionDTO = Field(description="Complete replacement content of the vehicle")


class VehicleArchiveRequestDTO(BaseModel):
    """Retire a vehicle or bring it back into service."""

    archived: bool = Field(description="True hides the vehicle from pickers and from the site")
