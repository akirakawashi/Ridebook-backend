"""Persistence queries for uploaded media metadata."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.infrastructure.database.repositories.locks import AdvisoryLock, advisory_xact_lock
from backend.infrastructure.database.repositories.rows import get_row
from backend.infrastructure.database.tables import Media


class MediaRepository:
    """Load and persist stored-object metadata."""

    @staticmethod
    async def lock_references(session: AsyncSession) -> None:
        """Serialize «is anything still using this file» against «start using it».

        A file is referenced by its URL from three other tables — a vehicle's gallery, a
        driver's portrait, the content document — so the deletion check is three reads of
        rows this request does not own, and the lock on the media row guards none of them:
        a dispatcher saving a vehicle does not take it and has no reason to.

        One lock for the whole subsystem rather than one per file: a writer would otherwise
        have to dig the ids back out of the URLs it is saving, including out of a document
        that is deliberately searched as text. What it costs is two dispatchers saving a
        registry entry one after another instead of at once.

        Taken before any row lock on both sides, so that no two paths ever want this lock
        and a row in opposite orders.
        """
        await advisory_xact_lock(session, AdvisoryLock.MEDIA_REFERENCES.whole)

    @staticmethod
    async def get(session: AsyncSession, media_id: UUID, *, for_update: bool = False) -> Media | None:
        """Return one media row by id, optionally locked for deletion."""
        return await get_row(session, Media, media_id, for_update=for_update)

    @staticmethod
    async def list_all(session: AsyncSession) -> Sequence[Media]:
        """Return every stored file, newest first."""
        stmt = select(Media).order_by(col(Media.created_at).desc(), col(Media.media_id))
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        object_key: str,
        file_name: str,
        media_type: str,
        size_bytes: int,
    ) -> Media:
        """Insert metadata for one freshly stored object."""
        record = Media(
            object_key=object_key,
            file_name=file_name,
            media_type=media_type,
            size_bytes=size_bytes,
        )
        session.add(record)
        await session.flush()
        return record

    @staticmethod
    async def delete(session: AsyncSession, record: Media) -> None:
        """Delete one media row."""
        await session.delete(record)
        await session.flush()
