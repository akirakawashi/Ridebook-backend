"""Trip administration request schemas."""

from uuid import UUID

from pydantic import BaseModel, Field

from backend.application.trips import TripDefinitionDTO


class TripCreateRequestDTO(BaseModel):
    """Create one trip."""

    definition: TripDefinitionDTO = Field(description="Complete content of the new trip")
    route_id: UUID | None = Field(
        default=None,
        description=(
            "Route this trip was generated from. A live link, not a label: re-applying "
            "the route finds its trips through it, and a route that has any is refused deletion"
        ),
    )


class TripUpdateRequestDTO(BaseModel):
    """Replace a trip's content using optimistic concurrency."""

    expected_version: int = Field(ge=1, description="Current trip version required for the update")
    definition: TripDefinitionDTO = Field(description="Complete replacement content of the trip")
