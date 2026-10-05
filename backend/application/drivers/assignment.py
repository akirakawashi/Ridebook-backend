"""The rule for attaching a driver to something that runs.

Trips and routes both point at a driver and both have to answer the same question before they
may: does this person exist, and are they still with the carrier. Deliberately a twin of
`vehicles.assignment` rather than a shared generic helper — the two rules read the same today,
but they answer about different things, and the messages a dispatcher sees are not the same
sentence. One module per entity keeps either free to grow its own conditions.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import TripValidationError
from backend.application.types.naming import full_name
from backend.infrastructure.database.repositories import DriverRepository


async def require_assignable(
    session: AsyncSession,
    driver_id: UUID | None,
    *,
    current_driver_id: UUID | None,
) -> None:
    """Refuse a driver who does not exist, or a retired one being newly assigned.

    Something already carrying a driver who has since left keeps them: the person who ran the
    trip is a fact, and refusing the edit would mean a fare could no longer be corrected just
    because they stopped driving for the carrier.
    """
    if driver_id is None or driver_id == current_driver_id:
        return
    driver = await DriverRepository.get(session, driver_id)
    if driver is None:
        raise TripValidationError(message="водитель не найден в справочнике")
    if driver.is_archived:
        name = full_name(driver.last_name, driver.first_name, driver.middle_name)
        raise TripValidationError(message=f"«{name}» больше не работает — выберите действующего водителя")


async def keep_if_assignable(session: AsyncSession, driver_id: UUID | None) -> UUID | None:
    """Return the driver only while they may still be attached to something new.

    Used when copying: a copy is a new route, and refusing the whole duplication over a driver
    who has left would be the wrong trade — the dispatcher wanted the stops and the fares.
    """
    if driver_id is None:
        return None
    driver = await DriverRepository.get(session, driver_id)
    return None if driver is None or driver.is_archived else driver_id
