"""Editable site-content request schemas."""

from pydantic import BaseModel, Field

from backend.application.content import SiteContentDTO


class SiteContentUpdateRequestDTO(BaseModel):
    """Replace the whole site content under optimistic concurrency."""

    expected_version: int = Field(ge=0, description="Version the editor loaded; 0 when nothing is saved yet")
    content: SiteContentDTO = Field(description="Complete replacement content of the public site")
