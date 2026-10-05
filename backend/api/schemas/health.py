"""Health-check response schema."""

from pydantic import BaseModel


class HealthResponseDTO(BaseModel):
    """API health status."""

    status: str
