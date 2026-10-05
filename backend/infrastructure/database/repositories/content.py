"""Persistence queries for editable site content."""

from uuid import uuid4

from sqlalchemy import cast
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text
from sqlmodel import col, select

from backend.infrastructure.database.tables import ContentBlock


class ContentRepository:
    """Load and persist content blocks."""

    @staticmethod
    async def get(session: AsyncSession, block_key: str, *, for_update: bool = False) -> ContentBlock | None:
        """Return one content block by key, optionally locked for a safe read-modify-write.

        The same pairing `rows.get_row` makes for the others, spelled out here because the key
        is not the primary key: a lock without `populate_existing` would return the row this
        session already holds, and lock a value nobody looked at again.
        """
        stmt = select(ContentBlock).where(col(ContentBlock.block_key) == block_key)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def create_if_absent(
        session: AsyncSession,
        *,
        block_key: str,
        body: dict[str, object],
    ) -> ContentBlock | None:
        """Insert the first version of a content block, or return None if somebody else did.

        ``ON CONFLICT DO NOTHING`` rather than an insert that assumes the row is missing: the
        lock taken while reading holds nothing when there is nothing to hold, so two first
        saves arriving together both see no block, both believe the version is zero and both
        insert. The loser used to get an integrity error — an answer about the database on a
        database that is fine. Here it gets nothing back, and the caller says the true thing:
        while it was writing, the version stopped being zero.
        """
        # The id and the first version are named rather than left to the model: those defaults
        # belong to the ORM, and a Core insert is not the ORM. `update` counts up from here.
        statement = (
            insert(ContentBlock)
            .values(content_block_id=uuid4(), block_key=block_key, body=body, version=1)
            .on_conflict_do_nothing(index_elements=[ContentBlock.block_key])
            .returning(ContentBlock)
        )
        return (await session.execute(statement)).scalar_one_or_none()

    @staticmethod
    async def update(session: AsyncSession, block: ContentBlock, *, body: dict[str, object]) -> ContentBlock:
        """Replace a block's body and bump its version."""
        block.body = body
        block.version += 1
        session.add(block)
        await session.flush()
        await session.refresh(block)
        return block

    @staticmethod
    async def references_url(session: AsyncSession, url: str) -> bool:
        """Return whether any saved content still points at a URL.

        The URL can sit in any of several fields (a vehicle photo, a driver portrait, a
        document file), so the whole document is searched as text rather than field by
        field — one query that cannot fall out of step with the content schema.
        """
        stmt = select(col(ContentBlock.block_key)).where(
            cast(col(ContentBlock.body), Text).contains(url, autoescape=True),
        )
        return (await session.execute(stmt)).first() is not None
