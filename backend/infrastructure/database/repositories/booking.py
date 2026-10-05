"""Persistence queries for bookings over stop intervals."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, case, func, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, select

from backend.application.types.enums import BookingStatus, PaymentStatus
from backend.application.types.naming import normalize_name
from backend.application.types.phones import phone_fragments
from backend.infrastructure.database.repositories.locks import AdvisoryLock, advisory_xact_lock
from backend.infrastructure.database.repositories.predicates import active_booking_condition
from backend.infrastructure.database.repositories.rows import get_row
from backend.infrastructure.database.tables import Booking, Customer, TripStop
from backend.infrastructure.database.types.search import contains_pattern


def _booking_query_conditions(query: str | None) -> list[ColumnElement[bool]]:
    """Return one broad search predicate per whitespace-delimited query token."""
    if not query:
        return []
    conditions = []
    for token in query.strip().split():
        pattern = contains_pattern(token)
        searched_booking = aliased(Booking, name="searched_booking")
        searched_stop = aliased(TripStop, name="searched_stop")
        searched_customer = aliased(Customer, name="searched_customer")
        # The passenger is matched on the folded columns, not on what they typed: the name is
        # searched the way it is stored, and «8999…» has to find the number kept as «+7999…»,
        # or the search disagrees with the rule that calls those one person.
        passenger_matches = (
            select(col(searched_booking.booking_id))
            .select_from(searched_booking)
            .join(searched_customer, col(searched_customer.customer_id) == col(searched_booking.customer_id))
            .where(
                or_(
                    col(searched_customer.name_key).like(
                        contains_pattern(normalize_name(token)), escape="\\"
                    ),
                    *(
                        col(searched_customer.phone_key).like(contains_pattern(fragment), escape="\\")
                        for fragment in phone_fragments(token)
                    ),
                ),
            )
        )
        origin_matches = select(col(searched_booking.booking_id)).where(
            col(searched_booking.origin_name).ilike(pattern, escape="\\"),
        )
        destination_matches = select(col(searched_booking.booking_id)).where(
            col(searched_booking.destination_name).ilike(pattern, escape="\\"),
        )
        route_matches = (
            select(col(searched_booking.booking_id))
            .select_from(searched_booking)
            .join(searched_stop, col(searched_stop.trip_id) == col(searched_booking.trip_id))
            .where(col(searched_stop.name).ilike(pattern, escape="\\"))
        )
        try:
            identifier = UUID(token)
        except ValueError:
            conditions.append(
                col(Booking.booking_id).in_(
                    passenger_matches.union(origin_matches, destination_matches, route_matches),
                ),
            )
        else:
            conditions.append(
                or_(
                    col(Booking.booking_id) == identifier,
                    col(Booking.trip_id) == identifier,
                ),
            )
    return conditions


def _booking_page_conditions(
    *,
    query: str | None,
    status: BookingStatus | None,
    payment_status: PaymentStatus | None,
    trip_id: UUID | None,
    departure_from: datetime | None,
    departure_to: datetime | None,
) -> list[ColumnElement[bool]]:
    """Build the shared predicates used by page and count queries."""
    conditions = _booking_query_conditions(query)
    if status is not None:
        conditions.append(col(Booking.status) == status)
    if payment_status is not None:
        conditions.append(col(Booking.payment_status) == payment_status)
    if trip_id is not None:
        conditions.append(col(Booking.trip_id) == trip_id)
    if departure_from is not None:
        conditions.append(col(Booking.departure_at) >= departure_from)
    if departure_to is not None:
        # Half-open, the way trips read it: a day is [00:00, next 00:00). One and the same
        # `departure_to` has to mean one and the same thing on both dispatcher pages.
        conditions.append(col(Booking.departure_at) < departure_to)
    return conditions


class BookingRepository:
    """Load and persist bookings."""

    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        trip_id: UUID,
        from_stop_id: UUID,
        to_stop_id: UUID,
        from_position: int,
        to_position: int,
        origin_name: str,
        destination_name: str,
        departure_at: datetime,
        arrival_at: datetime,
        customer_id: UUID,
        seats_count: int,
        unit_price: Decimal,
        total_amount: Decimal,
        currency: str,
        price_revision: int,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> Booking:
        """Insert one confirmed booking that holds its segment interval."""
        booking = Booking(
            trip_id=trip_id,
            from_stop_id=from_stop_id,
            to_stop_id=to_stop_id,
            from_position=from_position,
            to_position=to_position,
            origin_name=origin_name,
            destination_name=destination_name,
            departure_at=departure_at,
            arrival_at=arrival_at,
            customer_id=customer_id,
            seats_count=seats_count,
            unit_price=unit_price,
            total_amount=total_amount,
            currency=currency,
            price_revision=price_revision,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
        )
        session.add(booking)
        await session.flush()
        return booking

    @staticmethod
    async def lock_idempotency_key(session: AsyncSession, idempotency_key: str) -> None:
        """Serialize creates sharing a key, including requests for different trips."""
        await advisory_xact_lock(session, AdvisoryLock.IDEMPOTENCY.over(idempotency_key))

    @staticmethod
    async def get_by_idempotency_key(
        session: AsyncSession,
        idempotency_key: str,
    ) -> Booking | None:
        """Return the booking previously created with a request key."""
        stmt = select(Booking).where(col(Booking.idempotency_key) == idempotency_key)
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def get(session: AsyncSession, booking_id: UUID, *, for_update: bool = False) -> Booking | None:
        """Return one booking by id, optionally locked for mutation."""
        return await get_row(session, Booking, booking_id, for_update=for_update)

    @staticmethod
    async def list_for_trip(session: AsyncSession, trip_id: UUID) -> Sequence[Booking]:
        """Return every booking of a trip, newest first."""
        stmt = select(Booking).where(col(Booking.trip_id) == trip_id).order_by(col(Booking.created_at).desc())
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        limit: int,
        offset: int,
        query: str | None = None,
        status: BookingStatus | None = None,
        payment_status: PaymentStatus | None = None,
        trip_id: UUID | None = None,
        departure_from: datetime | None = None,
        departure_to: datetime | None = None,
    ) -> tuple[Sequence[Booking], int]:
        """Return one filtered dispatcher page and its total row count."""
        conditions = _booking_page_conditions(
            query=query,
            status=status,
            payment_status=payment_status,
            trip_id=trip_id,
            departure_from=departure_from,
            departure_to=departure_to,
        )

        count_stmt = select(func.count()).select_from(Booking).where(*conditions)
        total = (await session.execute(count_stmt)).scalar_one()
        stmt = (
            select(Booking)
            .where(*conditions)
            .order_by(col(Booking.created_at).desc(), col(Booking.booking_id))
            .limit(limit)
            .offset(offset)
        )
        bookings = tuple((await session.execute(stmt)).scalars().all())
        return bookings, total

    @staticmethod
    async def list_for_customer(
        session: AsyncSession,
        customer_id: UUID,
        *,
        now: datetime,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[Booking], int]:
        """Return one page of a passenger's own bookings, the nearest trip first, and the total.

        Two groups in one order: what is still ahead, soonest first, then what is behind —
        cancelled or already arrived — most recent first. The passenger opens this page to
        find the trip they are about to take, and the order things were bought in says
        nothing about which one that is.

        Ordered by departure the way ``ix_bookings_customer_departure`` is built. The group
        itself is not indexable — it asks about `now` — but it splits a page of one person's
        own bookings, and that sort happens on a handful of rows.
        """
        condition = col(Booking.customer_id) == customer_id
        total = (
            await session.execute(select(func.count()).select_from(Booking).where(condition))
        ).scalar_one()
        ahead = and_(
            col(Booking.status) == BookingStatus.CONFIRMED,
            col(Booking.arrival_at) > now,
        )
        stmt = (
            select(Booking)
            .where(condition)
            .order_by(
                case((ahead, 0), else_=1),
                # NULL for everything behind, so the group falls through to the key below it.
                # Postgres sorts NULLs last on ASC, which is where that group belongs anyway.
                case((ahead, col(Booking.departure_at))).asc(),
                col(Booking.departure_at).desc(),
                col(Booking.booking_id),
            )
            .limit(limit)
            .offset(offset)
        )
        return tuple((await session.execute(stmt)).scalars().all()), total

    @staticmethod
    async def list_active_for_trip(session: AsyncSession, trip_id: UUID) -> Sequence[Booking]:
        """Return bookings currently holding capacity on one trip."""
        stmt = (
            select(Booking)
            .where(col(Booking.trip_id) == trip_id)
            .where(active_booking_condition())
            .order_by(col(Booking.created_at))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def exists_for_trip(session: AsyncSession, trip_id: UUID) -> bool:
        """Return whether the trip has any historical booking."""
        stmt = select(col(Booking.booking_id)).where(col(Booking.trip_id) == trip_id).limit(1)
        return (await session.execute(stmt)).first() is not None

    @staticmethod
    async def trip_ids_with_bookings(session: AsyncSession, trip_ids: Sequence[UUID]) -> set[UUID]:
        """Return which of these trips carry any booking history, in one query."""
        if not trip_ids:
            return set()
        stmt = select(col(Booking.trip_id)).where(col(Booking.trip_id).in_(trip_ids)).distinct()
        return set((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def set_paid(
        session: AsyncSession,
        booking: Booking,
        *,
        now: datetime,
        reference: str,
    ) -> Booking:
        """Record one settled payment against a booking.

        ``reference`` is what the provider calls this payment; it is stored rather than derived
        so a row in the ledger can be matched to a row on their side without asking us.
        """
        booking.payment_status = PaymentStatus.PAID
        booking.paid_at = now
        booking.payment_reference = reference
        session.add(booking)
        await session.flush()
        return booking

    @staticmethod
    async def set_cancelled(session: AsyncSession, booking: Booking, *, now: datetime) -> Booking:
        """Cancel one loaded booking."""
        booking.status = BookingStatus.CANCELLED
        booking.cancelled_at = now
        session.add(booking)
        await session.flush()
        return booking

    @staticmethod
    async def cancel_active_for_trip(session: AsyncSession, trip_id: UUID, *, now: datetime) -> int:
        """Cancel every active booking of a trip in one query."""
        stmt = (
            update(Booking)
            .where(col(Booking.trip_id) == trip_id)
            .where(active_booking_condition())
            .values(status=BookingStatus.CANCELLED, cancelled_at=now)
            .returning(col(Booking.booking_id))
            .execution_options(synchronize_session=False)
        )
        return len((await session.execute(stmt)).scalars().all())
