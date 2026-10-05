"""Persistence queries for the driver registry."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.application.types.naming import normalize_name
from backend.infrastructure.database.tables import Driver
from backend.infrastructure.database.types.search import contains_pattern


class DriverRepository:
    """Load and persist drivers."""

    @staticmethod
    async def get(session: AsyncSession, driver_id: UUID) -> Driver | None:
        """Return one driver by id, archived or not."""
        return await session.get(Driver, driver_id)

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        query: str | None,
        phone_fragments: Sequence[str],
        include_archived: bool,
        public_only: bool = False,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[Driver], int]:
        """Return one alphabetical page of drivers and the total behind the filter.

        ``phone_fragments`` arrive already folded the way phone uniqueness folds them — that
        rule lives in the application layer, this query only escapes and matches. A dispatcher
        typing «8999…» has to find the driver stored as «+7 999 …», or the search would
        disagree with the rule calling those one person. There can be two readings of the same
        fragment, and matching either is what makes both a prefix and a tail findable.
        """
        conditions = []
        if query and query.strip():
            contains = contains_pattern(normalize_name(query))
            matches = [col(Driver.name_key).like(contains, escape="\\")]
            matches.extend(
                col(Driver.phone_key).like(contains_pattern(fragment), escape="\\")
                for fragment in phone_fragments
            )
            conditions.append(or_(*matches))
        if not include_archived:
            conditions.append(col(Driver.is_archived).is_(False))
        if public_only:
            conditions.append(col(Driver.is_public).is_(True))

        total = await session.scalar(sa_select(func.count()).select_from(Driver).where(*conditions)) or 0
        stmt = (
            select(Driver)
            .where(*conditions)
            .order_by(col(Driver.is_archived), col(Driver.name_key), col(Driver.driver_id))
            .limit(limit)
            .offset(offset)
        )
        return tuple((await session.execute(stmt)).scalars().all()), total

    @staticmethod
    async def list_by_ids(session: AsyncSession, driver_ids: Sequence[UUID]) -> Sequence[Driver]:
        """Return the named drivers, so a list of routes or trips can label them in one read."""
        if not driver_ids:
            return ()
        stmt = select(Driver).where(col(Driver.driver_id).in_(driver_ids))
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def find_by_phone_key(
        session: AsyncSession,
        *,
        phone_key: str,
        exclude_driver_id: UUID | None = None,
    ) -> Driver | None:
        """Return the driver already holding this number, ignoring the one being edited."""
        stmt = select(Driver).where(col(Driver.phone_key) == phone_key)
        if exclude_driver_id is not None:
            stmt = stmt.where(col(Driver.driver_id) != exclude_driver_id)
        return (await session.execute(stmt.limit(1))).scalar_one_or_none()

    @staticmethod
    async def references_photo(session: AsyncSession, url: str) -> bool:
        """Return whether any driver, retired or not, still uses this photo as their portrait."""
        stmt = select(col(Driver.driver_id)).where(col(Driver.photo) == url)
        return (await session.execute(stmt)).first() is not None

    @staticmethod
    async def create(session: AsyncSession, driver: Driver) -> Driver:
        """Insert one driver."""
        session.add(driver)
        await session.flush()
        await session.refresh(driver)
        return driver

    @staticmethod
    async def save(session: AsyncSession, driver: Driver) -> Driver:
        """Persist changes to one driver."""
        session.add(driver)
        await session.flush()
        await session.refresh(driver)
        return driver
