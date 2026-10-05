"""Persistence queries for passenger sessions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.infrastructure.database.tables import Customer, CustomerSession
from backend.infrastructure.database.types.constants import IP_ADDRESS_MAX_LENGTH, USER_AGENT_MAX_LENGTH


def _clipped(value: str | None, limit: int) -> str | None:
    """Cut a browser-supplied string to what its column holds.

    Clipped rather than refused: these two values are shown to their owner and decide nothing,
    so an unusually long header is a cosmetic problem, and turning it into a failed sign-in
    would be a real one.
    """
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed[:limit] if trimmed else None


class CustomerSessionRepository:
    """Load and persist the sessions a passenger is signed in with."""

    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        customer_id: UUID,
        token_hash: str,
        expires_at: datetime,
        user_agent: str | None,
        ip_address: str | None,
    ) -> CustomerSession:
        """Insert one session row for a freshly issued token."""
        row = CustomerSession(
            customer_id=customer_id,
            token_hash=token_hash,
            expires_at=expires_at,
            user_agent=_clipped(user_agent, USER_AGENT_MAX_LENGTH),
            ip_address=_clipped(ip_address, IP_ADDRESS_MAX_LENGTH),
        )
        session.add(row)
        await session.flush()
        return row

    @staticmethod
    async def get_active_with_customer(
        session: AsyncSession,
        token_hash: str,
        *,
        now: datetime,
    ) -> tuple[CustomerSession, Customer] | None:
        """Return the live session behind a token together with whose it is.

        One query rather than two: every authorised request needs both the row, to know when
        to push its deadline, and the account, to answer as somebody.
        """
        statement = (
            select(CustomerSession, Customer)
            .join(Customer, col(Customer.customer_id) == col(CustomerSession.customer_id))
            .where(col(CustomerSession.token_hash) == token_hash)
            .where(col(CustomerSession.expires_at) > now)
        )
        row = (await session.execute(statement)).first()
        return None if row is None else (row[0], row[1])

    @staticmethod
    async def renew(session: AsyncSession, row: CustomerSession, *, expires_at: datetime) -> None:
        """Push one session's deadline forward."""
        row.expires_at = expires_at
        session.add(row)
        await session.flush()

    @staticmethod
    async def delete_by_token_hash(session: AsyncSession, token_hash: str) -> None:
        """Sign out the one device holding this token."""
        await session.execute(delete(CustomerSession).where(col(CustomerSession.token_hash) == token_hash))

    @staticmethod
    async def delete_for_customer(session: AsyncSession, customer_id: UUID) -> None:
        """Sign out every device of one passenger."""
        await session.execute(delete(CustomerSession).where(col(CustomerSession.customer_id) == customer_id))

    @staticmethod
    async def delete_expired_for_customer(session: AsyncSession, customer_id: UUID, *, now: datetime) -> None:
        """Drop this passenger's dead sessions.

        Done at sign-in rather than by a sweeper: the rows are worthless the moment they
        expire, and the only moment anyone is guaranteed to look at this passenger's rows is
        when they come back. A global cleanup job would exist to do the same work later.
        """
        await session.execute(
            delete(CustomerSession)
            .where(col(CustomerSession.customer_id) == customer_id)
            .where(col(CustomerSession.expires_at) <= now),
        )
