"""Loading one row by primary key, with the lock that SQLAlchemy does not quite give.

`Session.get(..., with_for_update=...)` really does send `SELECT … FOR UPDATE`: the identity
map is skipped when it chooses how to load. What it does not do is set `populate_existing`,
and without that an object already in the session is handed back with the attributes it was
first loaded with — so the lock is taken and the re-read it was taken for never happens. The
two options have to travel together, which is why they travel from here.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.base import BaseModel


async def get_row[RowT: BaseModel](
    session: AsyncSession,
    entity: type[RowT],
    ident: UUID,
    *,
    for_update: bool,
) -> RowT | None:
    """Return one row by primary key — and, when it is locked, actually re-read it.

    `populate_existing` follows `for_update` rather than being on always: outside a lock it
    would overwrite attributes the caller is in the middle of changing.
    """
    return await session.get(entity, ident, with_for_update=for_update, populate_existing=for_update)
