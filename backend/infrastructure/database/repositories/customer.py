"""Persistence queries for passenger accounts."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.infrastructure.database.tables import Customer


class CustomerRepository:
    """Load and persist the people who book."""

    @staticmethod
    async def get_by_id(session: AsyncSession, customer_id: UUID) -> Customer:
        """Return the account a booking belongs to.

        Not optional: a booking cannot exist without one, the foreign key says so, and a caller
        forced to handle a None that the schema forbids would write a branch nobody can test.
        """
        return await session.get_one(Customer, customer_id)

    @staticmethod
    async def get_by_phone_key(session: AsyncSession, phone_key: str) -> Customer | None:
        """Return the account registered on this number, if there is one.

        The key arrives already folded: the rule that decides when two written numbers are the
        same person lives in the application layer, and this query only looks up what it was
        given. Matching on the raw column instead would let «8 999…» and «+7 999…» register
        twice past the unique index.
        """
        statement = select(Customer).where(col(Customer.phone_key) == phone_key)
        return (await session.execute(statement)).scalars().first()

    @staticmethod
    async def list_by_ids(session: AsyncSession, customer_ids: Sequence[UUID]) -> Sequence[Customer]:
        """Return the named accounts, so a page of bookings can be labelled in one read."""
        if not customer_ids:
            return ()
        statement = select(Customer).where(col(Customer.customer_id).in_(customer_ids))
        return tuple((await session.execute(statement)).scalars().all())

    @staticmethod
    async def create_if_absent(session: AsyncSession, customer: Customer) -> Customer | None:
        """Insert one account, or return None if this number is already registered.

        ``ON CONFLICT DO NOTHING`` rather than a check followed by an insert: two first
        bookings from one number arriving together would both find nothing and both insert,
        and the loser would get an integrity error that poisons the whole booking transaction.
        Here the loser simply gets nothing back and reads the winner's row.
        """
        statement = (
            insert(Customer)
            .values(
                customer_id=customer.customer_id,
                last_name=customer.last_name,
                first_name=customer.first_name,
                middle_name=customer.middle_name,
                name_key=customer.name_key,
                phone_key=customer.phone_key,
            )
            .on_conflict_do_nothing(index_elements=[Customer.phone_key])
            .returning(Customer)
        )
        return (await session.execute(statement)).scalars().first()
