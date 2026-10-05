"""Passenger accounts: one per confirmed phone number."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.customers.models import CustomerNameDTO
from backend.application.types.naming import full_name, normalize_name
from backend.infrastructure.database.repositories import CustomerRepository
from backend.infrastructure.database.tables import Customer


class CustomerService:
    """Find or open the account behind a confirmed phone number."""

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped session."""
        self._session = session

    async def get_by_phone(self, phone_key: str) -> Customer | None:
        """Return the account registered on a confirmed number, or None if it is new here.

        Separate from ``get_or_create`` because signing in has to be able to answer «no such
        passenger yet» without opening an account as a side effect of asking.
        """
        return await CustomerRepository.get_by_phone_key(self._session, phone_key)

    async def get_by_id(self, customer_id: UUID) -> Customer:
        """Return the account a live session belongs to."""
        return await CustomerRepository.get_by_id(self._session, customer_id)

    async def customers_by_id(self, customer_ids: Sequence[UUID]) -> dict[UUID, Customer]:
        """Return the named accounts keyed by id, for labelling a page of bookings in one read.

        Keyed rather than ordered, and named for it: the caller has a booking in hand and
        needs the passenger behind it, never the accounts as a list.
        """
        customers = await CustomerRepository.list_by_ids(self._session, customer_ids)
        return {customer.customer_id: customer for customer in customers}

    async def get_or_create(self, phone_key: str, name: CustomerNameDTO) -> Customer:
        """Return the account registered on this number, opening one if there is none.

        ``phone_key`` comes from a spent verification proof, never from a form: the account is
        opened for the number that actually answered a code.

        An existing account keeps its name. The passenger cannot rename themselves yet, and
        quietly overwriting the name from whatever the checkout form carried would do it
        behind their back — including when someone books a seat for a relative.
        """
        existing = await CustomerRepository.get_by_phone_key(self._session, phone_key)
        if existing is not None:
            return existing

        candidate = Customer(
            last_name=name.last_name.strip(),
            first_name=name.first_name.strip(),
            middle_name=name.middle_name.strip(),
            name_key=normalize_name(full_name(name.last_name, name.first_name, name.middle_name)),
            phone_key=phone_key,
        )
        created = await CustomerRepository.create_if_absent(self._session, candidate)
        if created is not None:
            return created

        # Two first bookings from one number at once: the other request won the unique index,
        # and its account is the one this booking belongs to.
        raced = await CustomerRepository.get_by_phone_key(self._session, phone_key)
        if raced is None:
            msg = f"customer for {phone_key} neither created nor found"
            raise RuntimeError(msg)
        return raced
