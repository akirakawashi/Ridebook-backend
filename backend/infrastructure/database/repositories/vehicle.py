"""Persistence queries for the vehicle registry."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.application.types.naming import normalize_name
from backend.infrastructure.database.tables import Vehicle
from backend.infrastructure.database.types.search import contains_pattern


class VehicleRepository:
    """Load and persist vehicles."""

    @staticmethod
    async def get(session: AsyncSession, vehicle_id: UUID) -> Vehicle | None:
        """Return one vehicle by id, archived or not."""
        return await session.get(Vehicle, vehicle_id)

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        query: str | None,
        plate_fragment: str | None,
        include_archived: bool,
        public_only: bool = False,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[Vehicle], int]:
        """Return one alphabetical page of vehicles and the total behind the filter.

        ``plate_fragment`` arrives already folded the way plate uniqueness folds it — that
        rule lives in the application layer, this query only escapes and matches. A
        dispatcher searching «X333» in Latin has to find the bus stored as «х333хх82», or
        the search would disagree with the rule calling those one vehicle.
        """
        conditions = []
        if query and query.strip():
            contains = contains_pattern(normalize_name(query))
            matches = [col(Vehicle.name_key).like(contains, escape="\\")]
            if plate_fragment:
                matches.append(col(Vehicle.plate_key).like(contains_pattern(plate_fragment), escape="\\"))
            conditions.append(or_(*matches))
        if not include_archived:
            conditions.append(col(Vehicle.is_archived).is_(False))
        if public_only:
            conditions.append(col(Vehicle.is_public).is_(True))

        total = await session.scalar(sa_select(func.count()).select_from(Vehicle).where(*conditions)) or 0
        stmt = (
            select(Vehicle)
            .where(*conditions)
            # `vehicle_id` last, the way every other listing here ends: a park holds several
            # buses of the same make, nothing makes `name_key` unique, and the order
            # of rows equal on everything before it is whatever the database felt like. Offset
            # paging cuts on exactly that order, so one of them repeats on the next page and
            # another is on no page at all.
            .order_by(col(Vehicle.is_archived), col(Vehicle.name_key), col(Vehicle.vehicle_id))
            .limit(limit)
            .offset(offset)
        )
        return tuple((await session.execute(stmt)).scalars().all()), total

    @staticmethod
    async def list_by_ids(session: AsyncSession, vehicle_ids: Sequence[UUID]) -> Sequence[Vehicle]:
        """Return the named vehicles, so a list of routes or trips can label them in one read."""
        if not vehicle_ids:
            return ()
        stmt = select(Vehicle).where(col(Vehicle.vehicle_id).in_(vehicle_ids))
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def find_by_plate_key(
        session: AsyncSession,
        *,
        plate_key: str,
        exclude_vehicle_id: UUID | None = None,
    ) -> Vehicle | None:
        """Return the vehicle already holding this plate, ignoring the one being edited."""
        stmt = select(Vehicle).where(col(Vehicle.plate_key) == plate_key)
        if exclude_vehicle_id is not None:
            stmt = stmt.where(col(Vehicle.vehicle_id) != exclude_vehicle_id)
        return (await session.execute(stmt.limit(1))).scalar_one_or_none()

    @staticmethod
    async def references_photo(session: AsyncSession, url: str) -> bool:
        """Return whether any vehicle, retired or not, still shows this photo.

        ``@>`` over the JSONB array rather than a scan in Python: a photo can sit at any
        position of any vehicle's gallery, and the check guards every media deletion.
        """
        stmt = select(col(Vehicle.vehicle_id)).where(col(Vehicle.photos).contains([url]))
        return (await session.execute(stmt)).first() is not None

    @staticmethod
    async def create(session: AsyncSession, vehicle: Vehicle) -> Vehicle:
        """Insert one vehicle."""
        session.add(vehicle)
        await session.flush()
        await session.refresh(vehicle)
        return vehicle

    @staticmethod
    async def save(session: AsyncSession, vehicle: Vehicle) -> Vehicle:
        """Persist changes to one vehicle."""
        session.add(vehicle)
        await session.flush()
        await session.refresh(vehicle)
        return vehicle
