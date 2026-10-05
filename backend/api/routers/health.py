"""Health-check route."""

from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter

from backend.api.schemas.health import HealthResponseDTO

router = APIRouter(route_class=DishkaRoute, tags=["health"])


@router.get("/health", summary="Health check", response_model=HealthResponseDTO)
async def health() -> HealthResponseDTO:
    """Return API liveness status."""
    return HealthResponseDTO(status="ok")
