"""Advisory locks, for the rules no constraint in this schema can enforce.

Some invariants here are not about one row. «This bus is not on two overlapping runs» is a
statement about a window computed from child rows, and «this route has one trip per date» is
about a date that is not a column at all — a unique index has nothing to be declared on. What
is left is to serialize the readers, and an advisory lock is how PostgreSQL does that without
inventing a row to lock.

Transaction-scoped on purpose: the lock is released by the commit or the rollback that ends
the work it guarded, so no caller has to remember to let go, and a failed request does not
leave a name locked behind it.
"""

from enum import StrEnum
from hashlib import sha256

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class AdvisoryLock(StrEnum):
    """What this process takes advisory locks over, declared rather than typed at each call.

    PostgreSQL keeps advisory locks in one flat 64-bit space shared by the whole database, so
    the only thing keeping a bus apart from a route is the word in front of the id. Listing
    the words here is what makes «the same id, two meanings» impossible instead of unlikely,
    the same way `CacheKeyspace` does it for Redis.
    """

    VEHICLE = "vehicle"
    DRIVER = "driver"
    ROUTE = "route"
    IDEMPOTENCY = "idempotency"
    MEDIA_REFERENCES = "media-references"

    def over(self, ident: object) -> str:
        """Name the lock this kind takes over one thing."""
        return f"{self.value}:{ident}"

    @property
    def whole(self) -> str:
        """Name the lock this kind takes over everything of its kind at once.

        A kind is locked whole when the thing being guarded is not one id: «no file is
        deleted while somebody is starting to point at it» is a statement about all of them,
        and a writer would have to know every id it is about to reference to lock them one
        by one.
        """
        return self.value


def lock_id_for(key: str) -> int:
    """Fold a name from `AdvisoryLock.over` or `.whole` into the 64-bit number PostgreSQL locks on."""
    return int.from_bytes(sha256(key.encode()).digest()[:8], byteorder="big", signed=True)


async def advisory_xact_lock(session: AsyncSession, *keys: str) -> None:
    """Hold every named lock until this transaction ends, waiting for whoever holds them.

    Taken in ascending order of the lock id rather than in the order asked for: two
    transactions that want the same pair in opposite orders deadlock, and ordering them here
    means no caller can introduce that by listing its keys the other way round.
    """
    for lock_id in sorted(lock_id_for(key) for key in keys):
        await session.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})
