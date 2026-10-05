"""Route-template request schemas."""

from datetime import date
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from backend.application.routes import RouteDefinitionDTO, route_name
from backend.application.types.constants import (
    POINT_MAX_LENGTH,
    ROUTE_GENERATE_MAX_DATES,
    SEATS_MAX_COUNT,
    TRIP_MAX_STOPS,
)


class RouteCreateRequestDTO(BaseModel):
    """Create one route template."""

    definition: RouteDefinitionDTO = Field(description="Complete content of the new route")


class RouteUpdateRequestDTO(BaseModel):
    """Replace a route template's content."""

    definition: RouteDefinitionDTO = Field(description="Complete replacement content of the route")


class RouteDuplicateRequestDTO(BaseModel):
    """Copy one route, optionally as the run back."""

    name: str = Field(min_length=1, max_length=POINT_MAX_LENGTH, description="Name of the copy")
    reverse: bool = Field(default=False, description="Walk the stops backwards and mirror the fare matrix")
    _check_name = field_validator("name")(route_name)


class RouteArchiveRequestDTO(BaseModel):
    """Retire a seasonal route or bring it back."""

    archived: bool = Field(description="True hides the route from the working list and from pickers")


class RouteTripsGenerateRequestDTO(BaseModel):
    """Create one trip per requested date from a route template.

    Dates are listed explicitly rather than as a period plus a weekday mask: expanding a
    calendar is a client concern, and an explicit list is what lets the dispatcher see and
    correct the exact set of days before anything is created.
    """

    dates: list[date] = Field(
        min_length=1,
        max_length=ROUTE_GENERATE_MAX_DATES,
        description="Local dates the first stop departs on; repeats are collapsed",
    )
    skipped_positions: list[Annotated[int, Field(ge=0)]] = Field(
        default_factory=list,
        max_length=TRIP_MAX_STOPS,
        description="Route stop positions none of these runs serve",
    )
    total_seats: int | None = Field(
        default=None,
        ge=1,
        le=SEATS_MAX_COUNT,
        description="Capacity override for this batch; the route's own value is used when omitted",
    )
    driver_id: UUID | None = Field(
        default=None,
        description=(
            "Driver for this batch. Omit the field to take the route's own; send it "
            "explicitly — `null` included — to override, so one batch can be handed to a "
            "stand-in without touching the schedule"
        ),
    )
    vehicle_id: UUID | None = Field(
        default=None,
        description=(
            "Vehicle for this batch. Omit the field to take the route's own; send it "
            "explicitly — `null` included — to override, so a batch can run with no vehicle "
            "even from a route that has one"
        ),
    )
