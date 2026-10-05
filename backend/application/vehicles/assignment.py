"""The rule for attaching a vehicle to something that runs.

Trips and routes both point at a vehicle and both have to answer the same question before
they may: does it exist, and is it still in service. The rule lives here rather than in
either service, because two copies of it would eventually stop being the same rule.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import TripValidationError
from backend.infrastructure.database.repositories import VehicleRepository


async def require_assignable(
    session: AsyncSession,
    vehicle_id: UUID | None,
    *,
    current_vehicle_id: UUID | None,
) -> None:
    """Refuse a vehicle that does not exist, or a retired one being newly assigned.

    Something already carrying a vehicle that has since been retired keeps it: the bus that
    ran the trip is a fact, and refusing the edit would mean a fare could no longer be
    corrected just because the machine left the fleet.
    """
    if vehicle_id is None or vehicle_id == current_vehicle_id:
        return
    vehicle = await VehicleRepository.get(session, vehicle_id)
    if vehicle is None:
        raise TripValidationError(message="транспортное средство не найдено в справочнике")
    if vehicle.is_archived:
        raise TripValidationError(message=f"«{vehicle.name}» списано — выберите машину из действующих")


async def keep_if_assignable(session: AsyncSession, vehicle_id: UUID | None) -> UUID | None:
    """Return the vehicle only while it may still be attached to something new.

    Used when copying: a copy is a new route, and refusing the whole duplication over a
    retired bus would be the wrong trade — the dispatcher wanted the stops and the fares.
    """
    if vehicle_id is None:
        return None
    vehicle = await VehicleRepository.get(session, vehicle_id)
    return None if vehicle is None or vehicle.is_archived else vehicle_id
