"""Use-case service for the vehicle registry."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import VehicleNotFoundError, VehiclePlateTakenError
from backend.application.types.constants import SHOWCASE_MAX_ITEMS
from backend.application.types.naming import normalize_name
from backend.application.vehicles.models import (
    VehicleCreateCommandDTO,
    VehicleDefinitionDTO,
    VehicleListResultDTO,
    VehicleResultDTO,
    VehicleShowcaseDTO,
    VehicleShowcaseListDTO,
    VehicleUpdateCommandDTO,
)
from backend.application.vehicles.plates import normalize_plate
from backend.infrastructure.database.repositories import MediaRepository, VehicleRepository
from backend.infrastructure.database.tables import Vehicle


class VehicleService:
    """Keep the list of buses a dispatcher assigns to trips.

    Entries are archived rather than deleted: a trip keeps pointing at the vehicle that ran
    it, and that link is what answers which bus carried them when a passenger complains or an
    insurer asks months later.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped database session."""
        self._session = session

    async def list_vehicles(
        self,
        *,
        query: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> VehicleListResultDTO:
        """Return one alphabetical page of vehicles, live ones first.

        Everything the registry holds, public or not: `is_public` decides what the site shows
        (see `list_showcase`), never what the dispatcher may see.
        """
        vehicles, total = await VehicleRepository.list_page(
            self._session,
            query=query,
            plate_fragment=normalize_plate(query) if query else None,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
        return VehicleListResultDTO(
            items=tuple(self._to_result(vehicle) for vehicle in vehicles),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def list_showcase(self) -> VehicleShowcaseListDTO:
        """Return the fleet the site shows: marked as public, and still in service."""
        vehicles, _ = await VehicleRepository.list_page(
            self._session,
            query=None,
            plate_fragment=None,
            include_archived=False,
            public_only=True,
            limit=SHOWCASE_MAX_ITEMS,
            offset=0,
        )
        return VehicleShowcaseListDTO(
            items=tuple(
                VehicleShowcaseDTO(
                    vehicle_id=vehicle.vehicle_id,
                    name=vehicle.name,
                    description=vehicle.description,
                    seats=vehicle.seats,
                    photos=tuple(vehicle.photos),
                )
                for vehicle in vehicles
            ),
        )

    async def get(self, vehicle_id: UUID) -> VehicleResultDTO:
        """Return one vehicle."""
        return self._to_result(await self._require_vehicle(vehicle_id))

    async def create(self, command: VehicleCreateCommandDTO) -> VehicleResultDTO:
        """Add one vehicle, refusing a plate the registry already holds."""
        await MediaRepository.lock_references(self._session)
        definition = command.definition
        plate_key = normalize_plate(definition.plate)
        await self._require_free_plate(plate_key)
        vehicle = await VehicleRepository.create(
            self._session,
            Vehicle(
                name=definition.name.strip(),
                name_key=normalize_name(definition.name),
                description=definition.description.strip(),
                plate=definition.plate.strip(),
                plate_key=plate_key,
                seats=definition.seats,
                photos=list(definition.photos),
                is_public=definition.is_public,
            ),
        )
        return self._to_result(vehicle)

    async def update(self, vehicle_id: UUID, command: VehicleUpdateCommandDTO) -> VehicleResultDTO:
        """Replace a vehicle's content.

        Trips already carrying this vehicle keep their own `total_seats`: a bus re-measured
        today must not shrink a run sold last week.
        """
        await MediaRepository.lock_references(self._session)
        vehicle = await self._require_vehicle(vehicle_id)
        definition = command.definition
        plate_key = normalize_plate(definition.plate)
        await self._require_free_plate(plate_key, exclude_vehicle_id=vehicle_id)
        self._apply(vehicle, definition, plate_key=plate_key)
        return self._to_result(await VehicleRepository.save(self._session, vehicle))

    async def set_archived(self, vehicle_id: UUID, *, archived: bool) -> VehicleResultDTO:
        """Retire a vehicle or bring it back; trips that used it are untouched either way."""
        vehicle = await self._require_vehicle(vehicle_id)
        vehicle.is_archived = archived
        return self._to_result(await VehicleRepository.save(self._session, vehicle))

    @staticmethod
    def _apply(vehicle: Vehicle, definition: VehicleDefinitionDTO, *, plate_key: str) -> None:
        vehicle.name = definition.name.strip()
        vehicle.name_key = normalize_name(definition.name)
        vehicle.description = definition.description.strip()
        vehicle.plate = definition.plate.strip()
        vehicle.plate_key = plate_key
        vehicle.seats = definition.seats
        vehicle.photos = list(definition.photos)
        vehicle.is_public = definition.is_public

    @staticmethod
    def _to_result(vehicle: Vehicle) -> VehicleResultDTO:
        return VehicleResultDTO(
            vehicle_id=vehicle.vehicle_id,
            name=vehicle.name,
            description=vehicle.description,
            plate=vehicle.plate,
            seats=vehicle.seats,
            photos=tuple(vehicle.photos),
            is_public=vehicle.is_public,
            is_archived=vehicle.is_archived,
            created_at=vehicle.created_at,
            updated_at=vehicle.updated_at,
        )

    async def _require_vehicle(self, vehicle_id: UUID) -> Vehicle:
        vehicle = await VehicleRepository.get(self._session, vehicle_id)
        if vehicle is None:
            raise VehicleNotFoundError
        return vehicle

    async def _require_free_plate(self, plate_key: str, *, exclude_vehicle_id: UUID | None = None) -> None:
        existing = await VehicleRepository.find_by_plate_key(
            self._session,
            plate_key=plate_key,
            exclude_vehicle_id=exclude_vehicle_id,
        )
        if existing is not None:
            raise VehiclePlateTakenError(message=f"госномер «{existing.plate}» уже есть в справочнике")
