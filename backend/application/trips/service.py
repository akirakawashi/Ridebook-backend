"""Trip use-case service for ordered stops, OD prices, and segment inventory."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import record as record_audit
from backend.application.drivers.assignment import require_assignable as require_assignable_driver
from backend.application.drivers.models import DriverPublicDTO
from backend.application.errors import (
    TripCannotCancelError,
    TripCannotUpdateError,
    TripHasBookingsError,
    TripNotFoundError,
    TripValidationError,
    TripVersionConflictError,
)
from backend.application.trips.inventory import interval_free_seats, segment_loads
from backend.application.trips.models import (
    AdminTripListItemDTO,
    AdminTripListResultDTO,
    AdminTripListSegmentDTO,
    TripCitySuggestionDTO,
    TripCitySuggestionListDTO,
    TripCreateCommandDTO,
    TripIntervalResultDTO,
    TripListItemDTO,
    TripListResultDTO,
    TripPriceDefinitionDTO,
    TripPriceResultDTO,
    TripPublicDTO,
    TripResultDTO,
    TripSegmentResultDTO,
    TripSnapshotDTO,
    TripStopDefinitionDTO,
    TripStopResultDTO,
    TripStopSuggestionListDTO,
    TripUpdateCommandDTO,
)
from backend.application.trips.naming import compose_stop_name, split_stop_name
from backend.application.trips.occupancy import require_free
from backend.application.trips.pagination import (
    decode_trip_cursor,
    encode_trip_cursor,
    make_trip_cursor,
    trip_feed_fingerprint,
)
from backend.application.trips.pricing import price_signature
from backend.application.trips.sales import last_sellable_departure
from backend.application.types.constants import DEFAULT_CURRENCY, LOCAL_TIME_ZONE, TRIP_MIN_STOPS
from backend.application.types.enums import (
    AdminTripStatusFilter,
    AuditAction,
    AuditTargetType,
    TripListSort,
    TripStatus,
)
from backend.application.types.naming import normalize_name
from backend.application.vehicles.assignment import require_assignable as require_assignable_vehicle
from backend.application.vehicles.models import VehiclePublicDTO
from backend.config.booking import BookingConfig
from backend.infrastructure.database.repositories import (
    BookingRepository,
    DictionaryRepository,
    DriverRepository,
    NewTripPriceDTO,
    NewTripStopDTO,
    TripRepository,
    VehicleRepository,
)
from backend.infrastructure.database.tables import (
    Booking,
    Driver,
    Trip,
    TripPrice,
    TripSegment,
    TripStop,
    Vehicle,
)


@dataclass(frozen=True, slots=True)
class _DictionaryEntryDTO:
    """The dictionary's answer about one (city, point) pair, kept for the rest of the request."""

    city_id: UUID
    stop_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class _TripAggregateDTO:
    """Loaded persistence records for one trip."""

    trip: Trip
    stops: tuple[TripStop, ...]
    prices: tuple[TripPrice, ...]
    segments: tuple[TripSegment, ...]
    active_bookings: tuple[Booking, ...]
    route_name: str | None = None
    vehicle: Vehicle | None = None
    driver: Driver | None = None


class TripService:
    """Manage multi-stop trips and passenger-facing OD offers."""

    def __init__(self, session: AsyncSession, booking_config: BookingConfig) -> None:
        """Store the session, the sales policy, and the dictionary read so far.

        The booking config is here because selling closes before boarding, and the feed and
        the trip card have to close with it: a card that offers a seat the booking endpoint
        will refuse is a passenger filling in a form for nothing.
        """
        self._session = session
        self._booking_config = booking_config
        self._dictionary: dict[tuple[str, str], _DictionaryEntryDTO] = {}

    async def list_available(
        self,
        *,
        origin: str | None = None,
        destination: str | None = None,
        travel_date: date | None = None,
        sort: TripListSort = TripListSort.TIME,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TripListResultDTO:
        """Return a lean keyset-paginated page of bookable offers."""
        now = datetime.now(UTC)
        normalized_origin = self._normalized_stop_name(origin)
        normalized_destination = self._normalized_stop_name(destination)
        fingerprint = trip_feed_fingerprint(
            origin=normalized_origin,
            destination=normalized_destination,
            travel_date=travel_date,
            sort=sort,
        )
        page_cursor = (
            decode_trip_cursor(cursor, expected_fingerprint=fingerprint, expected_sort=sort)
            if cursor is not None
            else None
        )
        departure_from, departure_to = self._travel_date_bounds(travel_date)
        candidates = await TripRepository.list_public_page(
            self._session,
            boardable_after=self._boardable_after(now),
            limit=limit + 1,
            origin=normalized_origin,
            destination=normalized_destination,
            departure_from=departure_from,
            departure_to=departure_to,
            sort=sort,
            after_departure_at=page_cursor.departure_at if page_cursor is not None else None,
            after_trip_id=page_cursor.trip_id if page_cursor is not None else None,
            after_price=page_cursor.price if page_cursor is not None else None,
        )
        has_more = len(candidates) > limit
        page = candidates[:limit]
        items = tuple(
            TripListItemDTO(
                trip_id=item.trip_id,
                from_stop_id=item.from_stop_id,
                to_stop_id=item.to_stop_id,
                origin=item.origin,
                destination=item.destination,
                departure_at=item.departure_at,
                arrival_at=item.arrival_at,
                price=item.price,
                currency=DEFAULT_CURRENCY,
                free_seats=item.free_seats,
                intermediate_stops=item.intermediate_stops,
                vehicle=VehiclePublicDTO.of(item.vehicle),
            )
            for item in page
        )
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = encode_trip_cursor(
                make_trip_cursor(
                    sort=sort,
                    departure_at=last.departure_at,
                    trip_id=last.trip_id,
                    price=last.price,
                    fingerprint=fingerprint,
                ),
            )
        return TripListResultDTO(items=items, has_more=has_more, next_cursor=next_cursor)

    async def list_stop_suggestions(
        self,
        *,
        city: str,
        query: str,
        limit: int = 8,
        bookable_only: bool = True,
    ) -> TripStopSuggestionListDTO:
        """Return stop-name suggestions from inside one city.

        Passengers are only offered points they can actually be picked up at; the
        dispatcher asks with ``bookable_only=False`` and gets the whole dictionary,
        because a route is usually built before any trip exists on it.
        """
        if not city.strip() or not query.strip():
            return TripStopSuggestionListDTO(items=())
        suggestions = await DictionaryRepository.list_stop_suggestions(
            self._session,
            city=city,
            query=query,
            limit=limit,
            reachable_after=datetime.now(UTC) if bookable_only else None,
        )
        return TripStopSuggestionListDTO(items=tuple(suggestions))

    async def list_city_suggestions(
        self,
        *,
        query: str,
        limit: int = 8,
        bookable_only: bool = True,
    ) -> TripCitySuggestionListDTO:
        """Return city suggestions for autocomplete, reachable by city name or by stop name."""
        if not query.strip():
            return TripCitySuggestionListDTO(items=())
        suggestions = await DictionaryRepository.list_city_suggestions(
            self._session,
            query=query,
            limit=limit,
            reachable_after=datetime.now(UTC) if bookable_only else None,
        )
        return TripCitySuggestionListDTO(
            items=tuple(
                TripCitySuggestionDTO(city=suggestion.city_name, stop=suggestion.stop_name)
                for suggestion in suggestions
            ),
        )

    async def get_available(
        self,
        trip_id: UUID,
        *,
        from_stop_id: UUID | None = None,
        to_stop_id: UUID | None = None,
    ) -> TripPublicDTO:
        """Return one trip offer for a selected interval."""
        now = datetime.now(UTC)
        aggregate = await self._load_one(trip_id)
        if aggregate.trip.status is not TripStatus.SCHEDULED:
            raise TripNotFoundError
        if (from_stop_id is None) != (to_stop_id is None):
            raise TripNotFoundError
        if from_stop_id is None:
            origin, destination = aggregate.stops[0], aggregate.stops[-1]
        else:
            if to_stop_id is None:
                raise TripNotFoundError
            stop_by_id = {stop.trip_stop_id: stop for stop in aggregate.stops}
            origin = stop_by_id.get(from_stop_id)
            destination = stop_by_id.get(to_stop_id)
            if origin is None or destination is None:
                raise TripNotFoundError
        boardable_after = self._boardable_after(now)
        offer = self._to_public(aggregate, origin, destination, boardable_after=boardable_after)
        if offer.departure_at <= boardable_after:
            raise TripNotFoundError
        return offer

    def _boardable_after(self, now: datetime) -> datetime:
        """Return the departure a stop must still be later than to be worth showing."""
        return last_sellable_departure(now, self._booking_config.sales_cutoff_minutes)

    async def list_all(
        self,
        *,
        limit: int,
        offset: int,
        query: str | None = None,
        status: AdminTripStatusFilter = AdminTripStatusFilter.ALL,
        departure_from: datetime | None = None,
        departure_to: datetime | None = None,
        route_id: UUID | None = None,
        vehicle_id: UUID | None = None,
        driver_id: UUID | None = None,
    ) -> AdminTripListResultDTO:
        """Return one filtered dispatcher page with segment occupancy."""
        now = datetime.now(UTC)
        trips, segment_loads, total = await TripRepository.list_all_page(
            self._session,
            now=now,
            limit=limit,
            offset=offset,
            query=query,
            status=status,
            departure_from=departure_from,
            departure_to=departure_to,
            route_id=route_id,
            vehicle_id=vehicle_id,
            driver_id=driver_id,
        )
        segments_by_trip: dict[UUID, list[AdminTripListSegmentDTO]] = defaultdict(list)
        capacity_by_trip = {trip.trip_id: trip.total_seats for trip in trips}
        for segment in segment_loads:
            total_seats = capacity_by_trip[segment.trip_id]
            segments_by_trip[segment.trip_id].append(
                AdminTripListSegmentDTO(
                    trip_segment_id=segment.trip_segment_id,
                    position=segment.position,
                    origin=segment.origin,
                    destination=segment.destination,
                    booked_seats=segment.booked_seats,
                    free_seats=max(0, total_seats - segment.booked_seats),
                ),
            )
        items = []
        for trip in trips:
            segments = tuple(segments_by_trip[trip.trip_id])
            maximum_load = max((segment.booked_seats for segment in segments), default=0)
            items.append(
                AdminTripListItemDTO(
                    trip_id=trip.trip_id,
                    origin=trip.origin,
                    destination=trip.destination,
                    departure_at=trip.departure_at,
                    arrival_at=trip.arrival_at,
                    price=trip.price,
                    total_seats=trip.total_seats,
                    booked_seats=maximum_load,
                    free_seats=max(0, trip.total_seats - maximum_load),
                    status=trip.status,
                    segments=segments,
                    route_id=trip.route_id,
                    route_name=trip.route_name,
                    vehicle=VehiclePublicDTO.of(trip.vehicle),
                    driver=DriverPublicDTO.of(trip.driver),
                ),
            )
        return AdminTripListResultDTO(
            items=tuple(items),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get(self, trip_id: UUID) -> TripResultDTO:
        """Return one complete trip aggregate for the dispatcher."""
        aggregate = await self._load_one(trip_id, with_route=True)
        return self._to_result(aggregate)

    async def create(self, command: TripCreateCommandDTO) -> TripResultDTO:
        """Create one trip with all stops, adjacent segments, and OD prices."""
        definition = command.definition
        self._require_future(self._required_departure(definition.stops[0]))
        await require_assignable_vehicle(self._session, definition.vehicle_id, current_vehicle_id=None)
        await require_assignable_driver(self._session, definition.driver_id, current_driver_id=None)
        await require_free(
            self._session,
            vehicle_id=definition.vehicle_id,
            driver_id=definition.driver_id,
            starts_at=self._required_departure(definition.stops[0]),
            ends_at=self._required_arrival(definition.stops[-1]),
        )
        trip = await TripRepository.create(
            self._session,
            total_seats=definition.total_seats,
            route_id=command.route_id,
            vehicle_id=definition.vehicle_id,
            driver_id=definition.driver_id,
        )
        await self._write_children(trip.trip_id, definition.stops, definition.prices)
        result = await self._reload(trip.trip_id)
        await record_audit(
            self._session,
            action=AuditAction.TRIP_CREATED,
            target_type=AuditTargetType.TRIP,
            target_id=trip.trip_id,
            before=None,
            after=self._snapshot(result),
        )
        return result

    async def update(self, trip_id: UUID, command: TripUpdateCommandDTO) -> TripResultDTO:
        """Replace trip content while preserving sold-booking history.

        The schedule lock is taken here rather than left to `require_free` below, and the
        reason is order, not the check. Route resync calls this in a loop and keeps the
        schedule lock from the first trip while it reaches for the row of the second; a
        dispatcher editing that second trip by hand would hold its row and reach for the same
        schedule — and the two would wait on each other until PostgreSQL killed one. Taking
        it before the row means every path takes these two in the same order, so the hand
        edit waits with nothing held instead. `require_free` asks for it again and gets it
        for free: this transaction already holds it.
        """
        await TripRepository.lock_schedule(
            self._session,
            vehicle_id=command.definition.vehicle_id,
            driver_id=command.definition.driver_id,
        )
        trip = await TripRepository.get(self._session, trip_id, for_update=True)
        if trip is None:
            raise TripNotFoundError
        if trip.version != command.expected_version:
            raise TripVersionConflictError

        now = datetime.now(UTC)
        current = await self._load_one(trip_id, trip=trip)
        if self._required_arrival(current.stops[-1]) <= now:
            raise TripCannotUpdateError
        definition = command.definition
        stops_changed = self._stop_signature(current.stops) != self._definition_stop_signature(
            definition.stops
        )
        # Only a schedule being set anew has to be in the future. A run already on the road
        # still has a driver who can fall ill and a bus that can break down, and the edit
        # window closes on arrival — which is what `TripCannotUpdateError` above says and
        # what the frontend enables its button by. Asked of every update, this refused them
        # all: a run with bookings may not have its stops touched, so its definition repeats
        # the departure it already has, and that moment is behind it.
        if stops_changed:
            self._require_future(self._required_departure(definition.stops[0]))
        await require_assignable_vehicle(
            self._session, definition.vehicle_id, current_vehicle_id=trip.vehicle_id
        )
        await require_assignable_driver(self._session, definition.driver_id, current_driver_id=trip.driver_id)
        if trip.status is not TripStatus.CANCELLED:
            await require_free(
                self._session,
                vehicle_id=definition.vehicle_id,
                driver_id=definition.driver_id,
                starts_at=self._required_departure(definition.stops[0]),
                ends_at=self._required_arrival(definition.stops[-1]),
                exclude_trip_id=trip_id,
            )
        before = self._snapshot(self._to_result(current))
        prices_changed = stops_changed or price_signature(current.prices) != price_signature(
            definition.prices,
        )

        has_bookings = await BookingRepository.exists_for_trip(self._session, trip_id)
        if stops_changed and has_bookings:
            raise TripValidationError(
                message="нельзя менять остановки или расписание рейса, по которому уже создавались брони",
            )

        loads = segment_loads(len(current.segments), current.active_bookings)
        maximum_load = max(loads, default=0)
        if definition.total_seats < maximum_load:
            raise TripValidationError(
                message=f"нельзя уменьшить число мест ниже максимальной загрузки участка ({maximum_load})",
            )

        if stops_changed:
            await TripRepository.delete_prices(self._session, trip_id)
            await TripRepository.delete_segments(self._session, trip_id)
            await TripRepository.delete_stops(self._session, trip_id)
            await self._session.flush()
            await self._write_children(trip_id, definition.stops, definition.prices)
        elif prices_changed:
            await TripRepository.delete_prices(self._session, trip_id)
            await self._session.flush()
            stops = await TripRepository.list_stops(self._session, trip_id)
            await TripRepository.create_prices(
                self._session,
                trip_id=trip_id,
                stops=stops,
                prices=self._new_prices(definition.prices),
            )

        await TripRepository.update_root(
            self._session,
            trip,
            total_seats=definition.total_seats,
            vehicle_id=definition.vehicle_id,
            driver_id=definition.driver_id,
            bump_price_revision=prices_changed,
        )
        result = await self._reload(trip_id)
        await record_audit(
            self._session,
            action=AuditAction.TRIP_UPDATED,
            target_type=AuditTargetType.TRIP,
            target_id=trip_id,
            before=before,
            after=self._snapshot(result),
        )
        return result

    async def cancel(self, trip_id: UUID) -> TripResultDTO:
        """Cancel a trip and cascade-cancel active interval bookings."""
        trip = await TripRepository.get(self._session, trip_id, for_update=True)
        if trip is None:
            raise TripNotFoundError
        if trip.status is TripStatus.CANCELLED:
            return await self._reload(trip_id)
        now = datetime.now(UTC)
        aggregate = await self._load_one(trip_id, trip=trip)
        if self._required_arrival(aggregate.stops[-1]) <= now:
            raise TripCannotCancelError
        before = self._snapshot(self._to_result(aggregate))
        await TripRepository.set_status(self._session, trip, status=TripStatus.CANCELLED)
        await BookingRepository.cancel_active_for_trip(self._session, trip_id, now=now)
        # TODO(ridebook): tell the passenger their trip is off. The transport is here now
        # (`SmsService`, a real provider behind it), so what is missing is the message itself and a
        # decision about what it costs to send one per cancelled seat. SMS is the only channel
        # this will ever have — the service holds a phone number and deliberately no address —
        # so until then a cancelled trip becomes visible on the passenger's own page and
        # nowhere else, and nobody is told at the moment it happens.
        result = await self._reload(trip_id)
        await record_audit(
            self._session,
            action=AuditAction.TRIP_CANCELLED,
            target_type=AuditTargetType.TRIP,
            target_id=trip_id,
            before=before,
            after=self._snapshot(result),
        )
        return result

    async def delete(self, trip_id: UUID) -> None:
        """Delete a trip that has no booking history."""
        trip = await TripRepository.get(self._session, trip_id, for_update=True)
        if trip is None:
            raise TripNotFoundError
        if await BookingRepository.exists_for_trip(self._session, trip_id):
            raise TripHasBookingsError
        before = self._snapshot(self._to_result(await self._load_one(trip_id, trip=trip)))
        await TripRepository.delete(self._session, trip)
        await record_audit(
            self._session,
            action=AuditAction.TRIP_DELETED,
            target_type=AuditTargetType.TRIP,
            target_id=trip_id,
            before=before,
        )

    async def _load_one(
        self,
        trip_id: UUID,
        *,
        trip: Trip | None = None,
        with_route: bool = False,
    ) -> _TripAggregateDTO:
        """Load one trip aggregate, naming its route only where the answer is shown.

        Passengers never see the route a trip came from, and audit snapshots do not record
        it, so the extra lookup is opt-in rather than paid on every load.
        """
        loaded_trip = trip or await TripRepository.get(self._session, trip_id)
        if loaded_trip is None:
            raise TripNotFoundError
        stops = tuple(await TripRepository.list_stops(self._session, trip_id))
        prices = tuple(await TripRepository.list_prices(self._session, trip_id))
        segments = tuple(await TripRepository.list_segments(self._session, trip_id))
        bookings = tuple(await BookingRepository.list_active_for_trip(self._session, trip_id))
        if len(stops) < TRIP_MIN_STOPS or len(segments) != len(stops) - 1:
            raise TripValidationError(message="структура остановок рейса повреждена")
        route_name = (
            await TripRepository.get_route_name(self._session, loaded_trip.route_id)
            if with_route and loaded_trip.route_id is not None
            else None
        )
        vehicle = await VehicleRepository.get(self._session, loaded_trip.vehicle_id)
        driver = await DriverRepository.get(self._session, loaded_trip.driver_id)
        return _TripAggregateDTO(loaded_trip, stops, prices, segments, bookings, route_name, vehicle, driver)

    async def _write_children(
        self,
        trip_id: UUID,
        stops: Sequence[TripStopDefinitionDTO],
        prices: Sequence[TripPriceDefinitionDTO],
    ) -> None:
        await self._read_dictionary(stops)
        persisted_stops = await TripRepository.create_stops(
            self._session,
            trip_id=trip_id,
            stops=tuple(
                self._new_trip_stop(position=position, stop=stop) for position, stop in enumerate(stops)
            ),
        )
        await TripRepository.create_segments(self._session, trip_id=trip_id, stops=persisted_stops)
        await TripRepository.create_prices(
            self._session,
            trip_id=trip_id,
            stops=persisted_stops,
            prices=self._new_prices(prices),
        )

    async def _reload(self, trip_id: UUID) -> TripResultDTO:
        return self._to_result(await self._load_one(trip_id, with_route=True))

    @staticmethod
    def _normalized_stop_name(value: str | None) -> str | None:
        """Reduce a typed origin or destination to the city the feed filters by.

        A passenger who pastes a whole stop label — «Симферополь (Ашан)», the way it reads
        on a trip card or in a shared link — means the city in front of it. Searching is the
        lenient end of the app, unlike creating a stop, where the same guess would quietly
        invent a city.
        """
        city_name, _ = split_stop_name(value or "")
        return normalize_name(city_name) or None

    async def _read_dictionary(self, stops: Sequence[TripStopDefinitionDTO]) -> None:
        """Resolve every (city, point) pair these stops name, once per request and in one order.

        Generating a month of runs asks about the same ten stops thirty times, and so does a
        resync; the answer cannot change inside one transaction, so it is read once. What is
        left is a handful of reads at the start of the batch instead of a couple of thousand
        spread through it.

        The order is the folded pairs', sorted, and that is the part that is not an optimisation:
        resolving a name inserts it when it is new, and an insert waits on another
        transaction's uncommitted row in the same unique index. Two batches introducing the
        same two new cities in opposite orders wait on each other until PostgreSQL kills one —
        so every caller walks them in the same order instead.
        """
        wanted = {self._dictionary_key(stop): (stop.city.strip(), stop.stop.strip()) for stop in stops}
        for key in sorted(wanted.keys() - self._dictionary.keys()):
            city_name, stop_name = wanted[key]
            city = await DictionaryRepository.get_or_create_city(self._session, name=city_name)
            point = await DictionaryRepository.get_or_create_stop(
                self._session,
                city_id=city.city_id,
                name=stop_name,
            )
            self._dictionary[key] = _DictionaryEntryDTO(
                city_id=city.city_id,
                stop_id=point.stop_id,
                name=compose_stop_name(city.name, point.name),
            )

    @staticmethod
    def _dictionary_key(stop: TripStopDefinitionDTO) -> tuple[str, str]:
        """Fold a stop the way the dictionary folds it, so two spellings are one question.

        The dictionary compares by `name_key`: «Симферополь» and «симферополь» are one entry
        there, and so are «Орёл» and «Орел». Keying on what was typed would ask the same
        question twice — and, worse, sort the two spellings to opposite ends of the walk,
        which is the one thing the order above must not depend on.
        """
        return normalize_name(stop.city), normalize_name(stop.stop)

    def _new_trip_stop(self, *, position: int, stop: TripStopDefinitionDTO) -> NewTripStopDTO:
        """Place one stop on a trip under the names the dictionary keeps.

        The city and the point are taken as given — the display name the client sent is
        ignored, and the stored one is rebuilt from the dictionary entries, so a trip can
        never carry a label that disagrees with the city passengers search by.
        """
        entry = self._dictionary[self._dictionary_key(stop)]
        return NewTripStopDTO(
            position=position,
            name=entry.name,
            city_id=entry.city_id,
            stop_id=entry.stop_id,
            arrival_at=stop.arrival_at,
            departure_at=stop.departure_at,
            pickup_allowed=stop.pickup_allowed,
            dropoff_allowed=stop.dropoff_allowed,
        )

    @staticmethod
    def _travel_date_bounds(travel_date: date | None) -> tuple[datetime | None, datetime | None]:
        if travel_date is None:
            return None, None
        start = datetime.combine(travel_date, time.min, tzinfo=LOCAL_TIME_ZONE)
        end = datetime.combine(travel_date + timedelta(days=1), time.min, tzinfo=LOCAL_TIME_ZONE)
        return start.astimezone(UTC), end.astimezone(UTC)

    @classmethod
    def _to_result(cls, aggregate: _TripAggregateDTO) -> TripResultDTO:
        stops = tuple(cls._stop_result(stop) for stop in aggregate.stops)
        price_results = tuple(cls._price_result(price) for price in aggregate.prices)
        price_by_pair = {(price.from_position, price.to_position): price for price in aggregate.prices}
        full_price = price_by_pair[(0, len(stops) - 1)]
        loads = segment_loads(len(aggregate.segments), aggregate.active_bookings)
        stop_by_id = {stop.trip_stop_id: stop for stop in aggregate.stops}
        segments = tuple(
            TripSegmentResultDTO(
                trip_segment_id=segment.trip_segment_id,
                position=segment.position,
                from_stop_id=segment.from_stop_id,
                to_stop_id=segment.to_stop_id,
                origin=stop_by_id[segment.from_stop_id].name,
                destination=stop_by_id[segment.to_stop_id].name,
                booked_seats=loads[segment.position],
                free_seats=max(0, aggregate.trip.total_seats - loads[segment.position]),
            )
            for segment in aggregate.segments
        )
        maximum_load = max(loads, default=0)
        departure_at = cls._required_departure(aggregate.stops[0])
        arrival_at = cls._required_arrival(aggregate.stops[-1])
        return TripResultDTO(
            trip_id=aggregate.trip.trip_id,
            origin=aggregate.stops[0].name,
            destination=aggregate.stops[-1].name,
            departure_at=departure_at,
            arrival_at=arrival_at,
            price=full_price.amount,
            total_seats=aggregate.trip.total_seats,
            booked_seats=maximum_load,
            free_seats=max(0, aggregate.trip.total_seats - maximum_load),
            sold_seats=sum(booking.seats_count for booking in aggregate.active_bookings),
            status=aggregate.trip.status,
            route_id=aggregate.trip.route_id,
            route_name=aggregate.route_name,
            vehicle=VehiclePublicDTO.of(aggregate.vehicle),
            driver=DriverPublicDTO.with_profile(aggregate.driver),
            version=aggregate.trip.version,
            price_revision=aggregate.trip.price_revision,
            stops=stops,
            prices=price_results,
            segments=segments,
            created_at=aggregate.trip.created_at,
            updated_at=aggregate.trip.updated_at,
        )

    @classmethod
    def _to_public(
        cls,
        aggregate: _TripAggregateDTO,
        origin: TripStop,
        destination: TripStop,
        *,
        boardable_after: datetime,
    ) -> TripPublicDTO:
        if (
            origin.position >= destination.position
            or not origin.pickup_allowed
            or not destination.dropoff_allowed
        ):
            raise TripNotFoundError
        price_by_positions = {(item.from_position, item.to_position): item for item in aggregate.prices}
        price = price_by_positions.get((origin.position, destination.position))
        if price is None:
            raise TripNotFoundError
        departure_at = cls._required_departure(origin)
        arrival_at = cls._required_arrival(destination)
        loads = segment_loads(len(aggregate.segments), aggregate.active_bookings)
        free_seats = interval_free_seats(
            total_seats=aggregate.trip.total_seats,
            loads=loads,
            from_position=origin.position,
            to_position=destination.position,
        )
        origin_options, destination_options = cls._public_interval_options(
            aggregate,
            boardable_after=boardable_after,
            origin=origin,
            destination=destination,
            loads=loads,
            price_by_positions=price_by_positions,
        )
        return TripPublicDTO(
            trip_id=aggregate.trip.trip_id,
            from_stop_id=origin.trip_stop_id,
            to_stop_id=destination.trip_stop_id,
            origin=origin.name,
            destination=destination.name,
            departure_at=departure_at,
            arrival_at=arrival_at,
            price=price.amount,
            currency=DEFAULT_CURRENCY,
            free_seats=free_seats,
            price_revision=aggregate.trip.price_revision,
            intermediate_stops=destination.position - origin.position - 1,
            stops=tuple(cls._stop_result(stop) for stop in aggregate.stops),
            origin_options=origin_options,
            destination_options=destination_options,
            vehicle=VehiclePublicDTO.with_photos(aggregate.vehicle),
            driver=DriverPublicDTO.with_profile(aggregate.driver),
        )

    @staticmethod
    def _public_interval_options(
        aggregate: _TripAggregateDTO,
        *,
        boardable_after: datetime,
        origin: TripStop,
        destination: TripStop,
        loads: tuple[int, ...],
        price_by_positions: dict[tuple[int, int], TripPrice],
    ) -> tuple[tuple[TripIntervalResultDTO, ...], tuple[TripIntervalResultDTO, ...]]:
        origin_free_by_position: dict[int, int] = {}
        running_free = aggregate.trip.total_seats
        for segment_position in range(destination.position - 1, -1, -1):
            segment_free = max(0, aggregate.trip.total_seats - loads[segment_position])
            running_free = min(running_free, segment_free)
            origin_free_by_position[segment_position] = running_free

        destination_free_by_position: dict[int, int] = {}
        running_free = aggregate.trip.total_seats
        for segment_position in range(origin.position, len(loads)):
            segment_free = max(0, aggregate.trip.total_seats - loads[segment_position])
            running_free = min(running_free, segment_free)
            destination_free_by_position[segment_position + 1] = running_free

        origin_options: list[TripIntervalResultDTO] = []
        destination_options: list[TripIntervalResultDTO] = []
        for option_origin in aggregate.stops:
            option_price = price_by_positions.get((option_origin.position, destination.position))
            # A stop no longer on sale is not an offer. `get_available` refuses one outright,
            # so a card that listed it would be advertising its own 404: the passenger picks a
            # boarding point the bus passed an hour ago — or one it reaches sooner than the
            # sales cutoff allows — and loses the whole trip, not just that option.
            if (
                option_origin.pickup_allowed
                and option_price is not None
                and option_origin.position < destination.position
                and option_origin.departure_at is not None
                and option_origin.departure_at > boardable_after
            ):
                origin_options.append(
                    TripIntervalResultDTO(
                        from_stop_id=option_origin.trip_stop_id,
                        to_stop_id=destination.trip_stop_id,
                        from_position=option_origin.position,
                        to_position=destination.position,
                        price=option_price.amount,
                        free_seats=origin_free_by_position[option_origin.position],
                    ),
                )
        for option_destination in aggregate.stops:
            option_price = price_by_positions.get((origin.position, option_destination.position))
            if (
                option_destination.dropoff_allowed
                and option_price is not None
                and option_destination.position > origin.position
            ):
                destination_options.append(
                    TripIntervalResultDTO(
                        from_stop_id=origin.trip_stop_id,
                        to_stop_id=option_destination.trip_stop_id,
                        from_position=origin.position,
                        to_position=option_destination.position,
                        price=option_price.amount,
                        free_seats=destination_free_by_position[option_destination.position],
                    ),
                )
        return tuple(origin_options), tuple(destination_options)

    @staticmethod
    def _stop_result(stop: TripStop) -> TripStopResultDTO:
        city_name, stop_name = split_stop_name(stop.name)
        return TripStopResultDTO(
            trip_stop_id=stop.trip_stop_id,
            position=stop.position,
            name=stop.name,
            city=city_name,
            stop=stop_name,
            arrival_at=stop.arrival_at,
            departure_at=stop.departure_at,
            pickup_allowed=stop.pickup_allowed,
            dropoff_allowed=stop.dropoff_allowed,
        )

    @staticmethod
    def _price_result(price: TripPrice) -> TripPriceResultDTO:
        return TripPriceResultDTO(
            trip_price_id=price.trip_price_id,
            from_stop_id=price.from_stop_id,
            to_stop_id=price.to_stop_id,
            from_position=price.from_position,
            to_position=price.to_position,
            amount=price.amount,
        )

    @staticmethod
    def _snapshot(result: TripResultDTO) -> TripSnapshotDTO:
        return TripSnapshotDTO(
            stops=tuple(
                TripStopDefinitionDTO(
                    name=stop.name,
                    city=stop.city,
                    stop=stop.stop,
                    arrival_at=stop.arrival_at,
                    departure_at=stop.departure_at,
                    pickup_allowed=stop.pickup_allowed,
                    dropoff_allowed=stop.dropoff_allowed,
                )
                for stop in result.stops
            ),
            prices=tuple(
                TripPriceDefinitionDTO(
                    from_position=price.from_position,
                    to_position=price.to_position,
                    amount=price.amount,
                )
                for price in result.prices
            ),
            total_seats=result.total_seats,
            status=result.status,
            version=result.version,
            price_revision=result.price_revision,
            vehicle_id=result.vehicle.vehicle_id if result.vehicle else None,
            driver_id=result.driver.driver_id if result.driver else None,
        )

    @staticmethod
    def _new_prices(prices: Sequence[TripPriceDefinitionDTO]) -> tuple[NewTripPriceDTO, ...]:
        return tuple(
            NewTripPriceDTO(
                from_position=price.from_position,
                to_position=price.to_position,
                amount=price.amount,
            )
            for price in prices
        )

    @classmethod
    def _stop_signature(cls, stops: Sequence[TripStop]) -> tuple[tuple[object, ...], ...]:
        return tuple(
            (
                normalize_name(stop.name),
                stop.arrival_at,
                stop.departure_at,
                stop.pickup_allowed,
                stop.dropoff_allowed,
            )
            for stop in stops
        )

    @classmethod
    def _definition_stop_signature(
        cls,
        stops: Sequence[TripStopDefinitionDTO],
    ) -> tuple[tuple[object, ...], ...]:
        """Describe requested stops the way persisted ones read, so only real edits count.

        Both sides collapse to the composed label under the dictionary's own idea of "the
        same name", which folds case and «ё». Re-saving a trip as «Щелкино» when the
        dictionary holds «Щёлкино» resolves to that very entry, so calling it a change of
        stops would refuse the edit outright on a trip that already has bookings.
        """
        return tuple(
            (
                normalize_name(compose_stop_name(stop.city, stop.stop)),
                stop.arrival_at,
                stop.departure_at,
                stop.pickup_allowed,
                stop.dropoff_allowed,
            )
            for stop in stops
        )

    @staticmethod
    def _required_arrival(stop: TripStop | TripStopDefinitionDTO) -> datetime:
        if stop.arrival_at is None:
            raise TripValidationError(
                message="структура расписания рейса повреждена: отсутствует время прибытия"
            )
        return stop.arrival_at

    @staticmethod
    def _required_departure(stop: TripStop | TripStopDefinitionDTO) -> datetime:
        if stop.departure_at is None:
            raise TripValidationError(
                message="структура расписания рейса повреждена: отсутствует время отправления"
            )
        return stop.departure_at

    @staticmethod
    def _require_future(departure_at: datetime) -> None:
        if departure_at <= datetime.now(UTC):
            raise TripValidationError(message="время отправления с первой остановки должно быть в будущем")
