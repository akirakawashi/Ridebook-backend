"""Vehicle-registry contracts and use-case service."""

from .models import (
    VehicleCreateCommandDTO,
    VehicleDefinitionDTO,
    VehicleListResultDTO,
    VehiclePublicDTO,
    VehicleResultDTO,
    VehicleShowcaseDTO,
    VehicleShowcaseListDTO,
    VehicleUpdateCommandDTO,
)
from .plates import normalize_plate
from .service import VehicleService

__all__ = [
    "VehicleCreateCommandDTO",
    "VehicleDefinitionDTO",
    "VehicleListResultDTO",
    "VehiclePublicDTO",
    "VehicleResultDTO",
    "VehicleService",
    "VehicleShowcaseDTO",
    "VehicleShowcaseListDTO",
    "VehicleUpdateCommandDTO",
    "normalize_plate",
]
