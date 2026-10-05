"""Driver-registry request schemas."""

from pydantic import BaseModel, Field

from backend.application.drivers import DriverDefinitionDTO


class DriverCreateRequestDTO(BaseModel):
    """Add one driver to the registry."""

    definition: DriverDefinitionDTO = Field(description="Complete content of the new driver")


class DriverUpdateRequestDTO(BaseModel):
    """Replace one driver's content."""

    definition: DriverDefinitionDTO = Field(description="Complete replacement content of the driver")


class DriverArchiveRequestDTO(BaseModel):
    """Retire a driver or bring them back."""

    archived: bool = Field(description="True hides the driver from pickers")
