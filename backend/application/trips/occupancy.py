"""The rule that one bus and one driver cannot be in two places at once.

A trip points at a machine and at a person, and neither can run two overlapping runs — the
first is physics, the second is a working day. The rule lives here rather than inside the
trip service because generation asks it for sixty dates in a row and the answer has to read
the same every time: which of the two is busy, and by which run.

Touching intervals are allowed on purpose: arriving at 11:40 and departing at 11:40 is an
ordinary turnaround, and refusing it would make a normal schedule unschedulable. A rest gap
between runs is a different rule, about labour rather than about physics, and is not one this
project has decided on.

A cancelled run holds nobody, so it is neither counted as an obstacle nor asked about: its
replacement legitimately took the same bus and driver, and editing the cancelled row later
must not run into the successor it was replaced by.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import TripValidationError
from backend.application.types.constants import LOCAL_TIME_ZONE
from backend.application.types.naming import full_name
from backend.infrastructure.database.repositories import DriverRepository, TripRepository, VehicleRepository


async def require_free(
    session: AsyncSession,
    *,
    vehicle_id: UUID | None,
    driver_id: UUID | None,
    starts_at: datetime,
    ends_at: datetime,
    exclude_trip_id: UUID | None = None,
) -> None:
    """Refuse a bus or a driver already busy with a live trip over this window.

    The lock comes first because the check alone decides nothing: two dispatchers saving at
    once both read a schedule without the other's trip in it, both are told the bus is free,
    and both write. Held until the transaction ends, so the second reader only looks once the
    first has either committed its trip or rolled it back.
    """
    await TripRepository.lock_schedule(session, vehicle_id=vehicle_id, driver_id=driver_id)
    conflicts = await TripRepository.list_overlapping(
        session,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
        starts_at=starts_at,
        ends_at=ends_at,
        exclude_trip_id=exclude_trip_id,
    )
    if not conflicts:
        return

    conflict = conflicts[0]
    when = _window(conflict.starts_at, conflict.ends_at)
    if vehicle_id is not None and conflict.vehicle_id == vehicle_id:
        vehicle = await VehicleRepository.get(session, vehicle_id)
        name = f"«{vehicle.name}»" if vehicle is not None else "выбранная машина"
        raise TripValidationError(message=f"{name} уже занята рейсом {when}")

    driver = await DriverRepository.get(session, driver_id) if driver_id is not None else None
    name = (
        f"«{full_name(driver.last_name, driver.first_name, driver.middle_name)}»"
        if driver
        else "выбранный водитель"
    )
    raise TripValidationError(message=f"{name} уже занят рейсом {when}")


def _window(starts_at: datetime, ends_at: datetime) -> str:
    """Spell the occupied window the way a dispatcher reads a schedule."""
    start = starts_at.astimezone(LOCAL_TIME_ZONE)
    end = ends_at.astimezone(LOCAL_TIME_ZONE)
    if start.date() == end.date():
        return f"{start:%d.%m} {start:%H:%M}–{end:%H:%M}"
    return f"{start:%d.%m %H:%M} – {end:%d.%m %H:%M}"
