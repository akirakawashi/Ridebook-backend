"""Booking use cases for priced stop intervals."""

import json
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import CUSTOMER_ACTOR, DISPATCHER_ACTOR
from backend.application.audit.recorder import record as record_audit
from backend.application.bookings.models import (
    AdminBookingItemDTO,
    AdminBookingListResultDTO,
    AdminBookingTripDTO,
    BookingCreateCommandDTO,
    BookingResultDTO,
    BookingSnapshotDTO,
    BookingSummaryDTO,
    CustomerBookingItemDTO,
    CustomerBookingListResultDTO,
)
from backend.application.customers import CustomerService
from backend.application.drivers.models import DriverPublicDTO
from backend.application.errors import (
    BookingCannotCancelError,
    BookingIdempotencyConflictError,
    BookingIdentityAmbiguousError,
    BookingInvalidIntervalError,
    BookingNotFoundError,
    BookingNotPayableError,
    BookingPriceChangedError,
    CustomerUnauthorizedError,
    NoSeatsAvailableError,
    TripNotBookableError,
    TripNotFoundError,
    VerificationCodeExpiredError,
)
from backend.application.trips.inventory import interval_free_seats, segment_loads
from backend.application.trips.models import TripStopResultDTO
from backend.application.trips.naming import split_stop_name
from backend.application.trips.sales import last_sellable_departure
from backend.application.types.constants import DEFAULT_CURRENCY
from backend.application.types.enums import (
    AuditAction,
    AuditTargetType,
    BookingStatus,
    PaymentStatus,
    TripStatus,
)
from backend.application.types.naming import full_name
from backend.application.types.phones import format_phone
from backend.application.vehicles.models import VehiclePublicDTO
from backend.application.verification import VerificationService
from backend.config.booking import BookingConfig
from backend.infrastructure.database.repositories import (
    BookingRepository,
    DriverRepository,
    TripRepository,
    VehicleRepository,
)
from backend.infrastructure.database.session import commit_now
from backend.infrastructure.database.tables import Booking, Customer, TripStop


class BookingService:
    """Manage interval holds, cancellation and the dispatcher's view of bookings."""

    def __init__(
        self,
        session: AsyncSession,
        customer_service: CustomerService,
        verification_service: VerificationService,
        booking_config: BookingConfig,
    ) -> None:
        """Store the request-scoped session and collaborators."""
        self._session = session
        self._customer_service = customer_service
        self._verification_service = verification_service
        self._booking_config = booking_config

    async def create(self, command: BookingCreateCommandDTO) -> BookingSummaryDTO:
        """Create a priced booking over a selected stop interval, holding its seats at once.

        The order of the first three steps is the correctness argument, and none of it is
        visible from the calls themselves. The idempotency key is locked *before* its booking
        is looked up, so a retry that arrives while the first attempt is still running waits
        instead of finding nothing and buying a second seat. The trip is then taken
        ``FOR UPDATE``, because free seats are counted from the bookings of that trip and the
        count is only worth anything if nobody else may add one until this transaction ends.

        Everything after that is a refusal with a reason: a trip past its sales cutoff, an
        interval nobody priced, a price the passenger was quoted before it changed. They are
        checked before seats are held so that a refusal costs nothing.
        """
        self._require_one_identity(command)
        request_fingerprint = self._request_fingerprint(command)
        await BookingRepository.lock_idempotency_key(self._session, command.idempotency_key)
        existing = await BookingRepository.get_by_idempotency_key(
            self._session,
            command.idempotency_key,
        )
        if existing is not None:
            if existing.request_fingerprint != request_fingerprint:
                raise BookingIdempotencyConflictError
            return self._summary(existing)

        trip = await TripRepository.get(self._session, command.trip_id, for_update=True)
        if trip is None:
            raise TripNotFoundError
        now = datetime.now(UTC)

        stops = await TripRepository.list_stops(self._session, command.trip_id)
        origin, destination, departure_at, arrival_at = self._resolve_interval(command, stops)

        boardable_after = last_sellable_departure(now, self._booking_config.sales_cutoff_minutes)
        if trip.status is not TripStatus.SCHEDULED or departure_at <= boardable_after:
            raise TripNotBookableError

        prices = await TripRepository.list_prices(self._session, command.trip_id)
        price = next(
            (
                item
                for item in prices
                if item.from_stop_id == command.from_stop_id and item.to_stop_id == command.to_stop_id
            ),
            None,
        )
        if price is None:
            raise BookingInvalidIntervalError
        if (
            trip.price_revision != command.expected_price_revision
            or price.amount != command.expected_unit_price
        ):
            raise BookingPriceChangedError

        active_bookings = await BookingRepository.list_active_for_trip(self._session, command.trip_id)
        loads = segment_loads(len(stops) - 1, active_bookings)
        free_seats = interval_free_seats(
            total_seats=trip.total_seats,
            loads=loads,
            from_position=origin.position,
            to_position=destination.position,
        )
        if free_seats < command.seats_count:
            raise NoSeatsAvailableError(message=f"доступно мест на выбранном участке: {free_seats}")

        customer = await self._buyer(command)

        total_amount = price.amount * command.seats_count
        try:
            booking = await BookingRepository.create(
                self._session,
                trip_id=command.trip_id,
                from_stop_id=origin.trip_stop_id,
                to_stop_id=destination.trip_stop_id,
                from_position=origin.position,
                to_position=destination.position,
                origin_name=origin.name,
                destination_name=destination.name,
                departure_at=departure_at,
                arrival_at=arrival_at,
                customer_id=customer.customer_id,
                seats_count=command.seats_count,
                unit_price=price.amount,
                total_amount=total_amount,
                currency=DEFAULT_CURRENCY,
                price_revision=trip.price_revision,
                idempotency_key=command.idempotency_key,
                request_fingerprint=request_fingerprint,
            )
            # Durable before its number is shown. The request's own commit runs after the
            # response has gone out, so a failure there reaches nobody: the passenger would be
            # holding a booking number for a row that was rolled back, and would find out by
            # not finding the trip in their account.
            await commit_now(self._session)
        except Exception:
            await self._give_the_proof_back(command, customer)
            raise
        return self._summary(booking)

    async def _give_the_proof_back(self, command: BookingCreateCommandDTO, customer: Customer) -> None:
        """Undo the one part of a failed booking PostgreSQL cannot roll back.

        A phone proof is spent with `GETDEL` in Redis, which knows nothing about the
        transaction that failed around it. Spending it any later is not the answer: the
        delete is what makes it single-use, and two bookings racing on one proof would both
        read it and both go through. So it is spent where it is and handed back when the work
        it named a buyer for did not happen — the proof was, in the end, spent on nothing.

        Best effort, deliberately: a store that cannot be reached to hand it back could not
        have been reached to take it either, and the error on its way out is the one worth
        reporting.
        """
        if command.verification_id is None:
            return
        with suppress(Exception):
            await self._verification_service.return_confirmed_phone(
                command.verification_id, customer.phone_key
            )

    @staticmethod
    def _require_one_identity(command: BookingCreateCommandDTO) -> None:
        """Refuse a booking that names its buyer twice, or not at all.

        Checked before anything is read or locked, because it is a defect in the request rather
        than a conflict with the trip.
        """
        if command.customer_id is not None and command.verification_id is not None:
            raise BookingIdentityAmbiguousError
        if command.customer_id is None and command.verification_id is None:
            raise CustomerUnauthorizedError

    async def _buyer(self, command: BookingCreateCommandDTO) -> Customer:
        """Return the account this booking belongs to, spending a phone proof if that is how.

        A session is already proof of the same thing a code proves — this number answered one,
        minutes or weeks ago — so a signed-in passenger is not asked to prove it twice.

        Without a session the proof is spent here, as late as possible: everything that can
        refuse this booking has already refused it, so a passenger who picked a sold-out
        interval keeps their confirmed phone and can try another one without a new code.
        """
        if command.customer_id is not None:
            return await self._customer_service.get_by_id(command.customer_id)

        # Already refused by _require_one_identity before anything was locked; repeated here
        # because this is the branch that needs both values to exist, and saying so is worth
        # more than an assert that only the type checker reads.
        if command.verification_id is None or command.customer is None:
            raise CustomerUnauthorizedError

        phone_key = await self._verification_service.take_confirmed_phone(command.verification_id)
        if phone_key is None:
            raise VerificationCodeExpiredError
        return await self._customer_service.get_or_create(phone_key, command.customer)

    @staticmethod
    def _resolve_interval(
        command: BookingCreateCommandDTO,
        stops: Sequence[TripStop],
    ) -> tuple[TripStop, TripStop, datetime, datetime]:
        """Return the boarding and alighting stops with their times, or refuse the interval.

        One error covers every way a pair of stops can be unbookable — unknown, backwards, or
        a point the bus only passes through. Telling a passenger which of those it was would
        describe the timetable to them one request at a time.
        """
        stop_by_id = {stop.trip_stop_id: stop for stop in stops}
        origin = stop_by_id.get(command.from_stop_id)
        destination = stop_by_id.get(command.to_stop_id)
        if (
            origin is None
            or destination is None
            or origin.position >= destination.position
            or not origin.pickup_allowed
            or not destination.dropoff_allowed
        ):
            raise BookingInvalidIntervalError
        if origin.departure_at is None or destination.arrival_at is None:
            raise BookingInvalidIntervalError
        return origin, destination, origin.departure_at, destination.arrival_at

    async def pay(self, booking_id: UUID) -> BookingSummaryDTO:
        """Settle one booking against the mock payment provider.

        Identified by booking id alone, deliberately. A real acquirer confirms a payment from
        its own servers, not from the passenger's browser — so the caller this endpoint is
        shaped for is the provider callback that will replace the mock, authenticated by its
        signature rather than by whoever is holding a session here.

        Paying twice is not an error: providers retry a callback until it is acknowledged, and
        the second delivery states the same settled fact as the first.
        """
        booking = await BookingRepository.get(self._session, booking_id, for_update=True)
        if booking is None:
            raise BookingNotFoundError
        if booking.payment_status is PaymentStatus.PAID:
            return self._summary(booking)
        now = datetime.now(UTC)
        if booking.status is BookingStatus.CANCELLED or booking.arrival_at <= now:
            raise BookingNotPayableError

        customer = await self._customer_service.get_by_id(booking.customer_id)
        before = self._snapshot(booking, customer)
        await BookingRepository.set_paid(
            self._session,
            booking,
            now=now,
            reference=f"mock-{uuid4()}",
        )
        await record_audit(
            self._session,
            actor=CUSTOMER_ACTOR,
            action=AuditAction.BOOKING_PAID,
            target_type=AuditTargetType.BOOKING,
            target_id=booking_id,
            before=before,
            after=self._snapshot(booking, customer),
        )
        return self._summary(booking)

    async def cancel_by_dispatcher(self, booking_id: UUID) -> None:
        """Cancel a passenger booking by id and record an audit entry."""
        await self._cancel(booking_id, actor=DISPATCHER_ACTOR)

    async def cancel_by_customer(self, customer_id: UUID, booking_id: UUID) -> None:
        """Cancel one of the caller's own bookings.

        Somebody else's booking answers «not found» rather than «forbidden»: to anyone who did
        not make it the two are the same situation, and separating them would confirm which
        booking ids exist to whoever is trying them.
        """
        await self._cancel(booking_id, actor=CUSTOMER_ACTOR, owner_id=customer_id)

    async def _cancel(self, booking_id: UUID, *, actor: str, owner_id: UUID | None = None) -> None:
        """Cancel one booking, journalling who did it."""
        booking = await BookingRepository.get(self._session, booking_id, for_update=True)
        if booking is None or (owner_id is not None and booking.customer_id != owner_id):
            raise BookingNotFoundError
        if booking.status is BookingStatus.CANCELLED:
            return
        now = datetime.now(UTC)
        if booking.arrival_at <= now:
            raise BookingCannotCancelError
        customer = await self._customer_service.get_by_id(booking.customer_id)
        before = self._snapshot(booking, customer)
        await BookingRepository.set_cancelled(self._session, booking, now=now)
        await record_audit(
            self._session,
            actor=actor,
            action=AuditAction.BOOKING_CANCELLED,
            target_type=AuditTargetType.BOOKING,
            target_id=booking_id,
            before=before,
            after=self._snapshot(booking, customer),
        )

    async def list_for_customer(
        self, customer_id: UUID, *, limit: int, offset: int
    ) -> CustomerBookingListResultDTO:
        """Return one page of the caller's own bookings, newest first.

        The account is read once rather than per row: every booking on this page belongs to the
        same passenger by construction.

        Ordering is the repository's, and it is by departure rather than by purchase: the page
        answers "which trip am I about to take", not "what did I buy last".
        """
        bookings, total = await BookingRepository.list_for_customer(
            self._session,
            customer_id,
            now=datetime.now(UTC),
            limit=limit,
            offset=offset,
        )
        customer = await self._customer_service.get_by_id(customer_id)
        vehicles, drivers = await self._crews_by_trip(bookings)
        return CustomerBookingListResultDTO(
            items=tuple(
                CustomerBookingItemDTO(
                    **self._result(booking, customer).model_dump(),
                    vehicle=vehicles.get(booking.trip_id),
                    driver=drivers.get(booking.trip_id),
                )
                for booking in bookings
            ),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def list_for_trip(self, trip_id: UUID) -> tuple[BookingResultDTO, ...]:
        """Return all bookings of a trip for the dispatcher."""
        if await TripRepository.get(self._session, trip_id) is None:
            raise TripNotFoundError
        bookings = await BookingRepository.list_for_trip(self._session, trip_id)
        customers = await self._customers_by_id(bookings)
        return tuple(self._result(booking, customers[booking.customer_id]) for booking in bookings)

    async def list_all(
        self,
        *,
        limit: int,
        offset: int,
        query: str | None = None,
        status: BookingStatus | None = None,
        payment_status: PaymentStatus | None = None,
        trip_id: UUID | None = None,
        departure_from: datetime | None = None,
        departure_to: datetime | None = None,
    ) -> AdminBookingListResultDTO:
        """Return a paginated global dispatcher listing without per-trip requests."""
        bookings, total = await BookingRepository.list_page(
            self._session,
            limit=limit,
            offset=offset,
            query=query,
            status=status,
            payment_status=payment_status,
            trip_id=trip_id,
            departure_from=departure_from,
            departure_to=departure_to,
        )
        customers = await self._customers_by_id(bookings)
        trip_ids = tuple(dict.fromkeys(booking.trip_id for booking in bookings))
        stops = await TripRepository.list_stops_for_trips(self._session, trip_ids)
        stops_by_trip: dict[UUID, list[TripStopResultDTO]] = {
            current_trip_id: [] for current_trip_id in trip_ids
        }
        for stop in stops:
            city_name, stop_name = split_stop_name(stop.name)
            stops_by_trip[stop.trip_id].append(
                TripStopResultDTO(
                    trip_stop_id=stop.trip_stop_id,
                    position=stop.position,
                    name=stop.name,
                    city=city_name,
                    stop=stop_name,
                    arrival_at=stop.arrival_at,
                    departure_at=stop.departure_at,
                    pickup_allowed=stop.pickup_allowed,
                    dropoff_allowed=stop.dropoff_allowed,
                ),
            )

        items = []
        for booking in bookings:
            trip_stops = tuple(stops_by_trip[booking.trip_id])
            if not trip_stops:
                continue
            departure_at = trip_stops[0].departure_at
            arrival_at = trip_stops[-1].arrival_at
            if departure_at is None or arrival_at is None:
                continue
            trip = AdminBookingTripDTO(
                trip_id=booking.trip_id,
                origin=trip_stops[0].name,
                destination=trip_stops[-1].name,
                departure_at=departure_at,
                arrival_at=arrival_at,
                stops=trip_stops,
            )
            items.append(
                AdminBookingItemDTO(
                    **self._result(booking, customers[booking.customer_id]).model_dump(),
                    trip=trip,
                ),
            )
        return AdminBookingListResultDTO(items=tuple(items), total=total, limit=limit, offset=offset)

    async def _customers_by_id(self, bookings: Sequence[Booking]) -> dict[UUID, Customer]:
        """Load the accounts behind a page of bookings in one query."""
        return await self._customer_service.customers_by_id(
            tuple(dict.fromkeys(booking.customer_id for booking in bookings)),
        )

    async def _crews_by_trip(
        self, bookings: Sequence[Booking]
    ) -> tuple[dict[UUID, VehiclePublicDTO], dict[UUID, DriverPublicDTO]]:
        """Return who and what runs each trip on this page, keyed by trip.

        Three reads for the whole page rather than three per booking: a passenger who books
        the same run there and back has one trip named twice, and a page of ten bookings is
        still one query per kind.

        The vehicle comes with its gallery, unlike in the public feed. There the photos are
        left out because twenty cards of unresized phone pictures are the end of the search
        page; here the page is one passenger's own few bookings, and the picture is the
        fastest answer to "which bus is mine" at the stop.
        """
        trip_ids = {booking.trip_id for booking in bookings}
        trips = await TripRepository.list_by_ids(self._session, tuple(trip_ids))
        vehicle_rows = await VehicleRepository.list_by_ids(
            self._session, tuple({trip.vehicle_id for trip in trips})
        )
        driver_rows = await DriverRepository.list_by_ids(
            self._session, tuple({trip.driver_id for trip in trips})
        )
        vehicles = {
            vehicle.vehicle_id: dto
            for vehicle in vehicle_rows
            if (dto := VehiclePublicDTO.with_photos(vehicle)) is not None
        }
        drivers = {
            driver.driver_id: dto
            for driver in driver_rows
            if (dto := DriverPublicDTO.with_profile(driver)) is not None
        }
        return (
            {trip.trip_id: vehicles[trip.vehicle_id] for trip in trips if trip.vehicle_id in vehicles},
            {trip.trip_id: drivers[trip.driver_id] for trip in trips if trip.driver_id in drivers},
        )

    def _result(self, booking: Booking, customer: Customer) -> BookingResultDTO:
        return BookingResultDTO(
            booking_id=booking.booking_id,
            trip_id=booking.trip_id,
            from_stop_id=booking.from_stop_id,
            to_stop_id=booking.to_stop_id,
            origin=booking.origin_name,
            destination=booking.destination_name,
            departure_at=booking.departure_at,
            arrival_at=booking.arrival_at,
            customer_id=customer.customer_id,
            customer_name=full_name(customer.last_name, customer.first_name, customer.middle_name),
            customer_phone=format_phone(customer.phone_key),
            seats_count=booking.seats_count,
            unit_price=booking.unit_price,
            total_amount=booking.total_amount,
            currency=booking.currency,
            price_revision=booking.price_revision,
            status=booking.status,
            payment_status=booking.payment_status,
            created_at=booking.created_at,
            paid_at=booking.paid_at,
            cancelled_at=booking.cancelled_at,
        )

    @staticmethod
    def _summary(booking: Booking) -> BookingSummaryDTO:
        return BookingSummaryDTO(
            booking_id=booking.booking_id,
            trip_id=booking.trip_id,
            from_stop_id=booking.from_stop_id,
            to_stop_id=booking.to_stop_id,
            origin=booking.origin_name,
            destination=booking.destination_name,
            seats_count=booking.seats_count,
            unit_price=booking.unit_price,
            total_amount=booking.total_amount,
            currency=booking.currency,
            status=booking.status,
            payment_status=booking.payment_status,
            created_at=booking.created_at,
        )

    @staticmethod
    def _snapshot(booking: Booking, customer: Customer) -> BookingSnapshotDTO:
        """Freeze what a booking looked like, naming the passenger rather than pointing at them.

        The journal is read by a person months later, and an account id tells them nothing —
        the whole point of the entry is which booking of whose was touched and when.
        """
        return BookingSnapshotDTO(
            trip_id=booking.trip_id,
            from_stop_id=booking.from_stop_id,
            to_stop_id=booking.to_stop_id,
            origin=booking.origin_name,
            destination=booking.destination_name,
            customer_name=full_name(customer.last_name, customer.first_name, customer.middle_name),
            customer_phone=format_phone(customer.phone_key),
            seats_count=booking.seats_count,
            unit_price=booking.unit_price,
            total_amount=booking.total_amount,
            currency=booking.currency,
            price_revision=booking.price_revision,
            status=booking.status,
            payment_status=booking.payment_status,
            payment_reference=booking.payment_reference,
        )

    @staticmethod
    def _request_fingerprint(command: BookingCreateCommandDTO) -> str:
        """Hash the semantic request body associated with an idempotency key."""
        payload = {
            "trip_id": str(command.trip_id),
            "from_stop_id": str(command.from_stop_id),
            "to_stop_id": str(command.to_stop_id),
            "customer_id": str(command.customer_id) if command.customer_id is not None else None,
            "customer": command.customer.model_dump() if command.customer is not None else None,
            "seats_count": command.seats_count,
            "expected_unit_price": str(command.expected_unit_price.normalize()),
            "expected_price_revision": command.expected_price_revision,
        }
        canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return sha256(canonical.encode()).hexdigest()
