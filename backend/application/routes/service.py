"""Use-case service for route templates and the trips generated from them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import record as record_audit
from backend.application.drivers.assignment import (
    keep_if_assignable as keep_assignable_driver,
)
from backend.application.drivers.assignment import (
    require_assignable as require_assignable_driver,
)
from backend.application.drivers.models import DriverPublicDTO
from backend.application.errors import (
    RouteHasNoStopsError,
    RouteHasTripsError,
    RouteNameTakenError,
    RouteNotFoundError,
    TripCannotUpdateError,
    TripValidationError,
    TripVersionConflictError,
)
from backend.application.routes.generation import (
    GenerationContextDTO,
    definition_for,
    draft_for,
    generated_roles,
    require_assignment,
    subset_prices,
)
from backend.application.routes.models import (
    GeneratedTripDTO,
    RouteCreateCommandDTO,
    RouteDefinitionDTO,
    RouteDuplicateCommandDTO,
    RouteListItemDTO,
    RouteListResultDTO,
    RoutePriceResultDTO,
    RouteResultDTO,
    RouteResyncPlanDTO,
    RouteResyncResultDTO,
    RouteResyncSkippedDTO,
    RouteResyncSkipReason,
    RouteResyncTripDTO,
    RouteStopDefinitionDTO,
    RouteStopResultDTO,
    RouteTripDateDTO,
    RouteTripDateListDTO,
    RouteTripsGenerateCommandDTO,
    RouteTripsGenerateResultDTO,
    RouteTripSkipReason,
    RouteUpdateCommandDTO,
    SkippedTripDTO,
)
from backend.application.routes.reversal import (
    copied_prices,
    copied_stops,
    reversed_prices,
    reversed_stops,
)
from backend.application.trips.models import (
    TripCreateCommandDTO,
    TripDraftDTO,
    TripUpdateCommandDTO,
)
from backend.application.trips.naming import compose_stop_name
from backend.application.trips.service import TripService
from backend.application.types.constants import LOCAL_TIME_ZONE, TRIP_MIN_STOPS
from backend.application.types.enums import AuditAction, AuditTargetType, TripStatus
from backend.application.types.naming import full_name, normalize_name
from backend.application.vehicles.assignment import (
    keep_if_assignable as keep_assignable_vehicle,
)
from backend.application.vehicles.assignment import (
    require_assignable as require_assignable_vehicle,
)
from backend.application.vehicles.models import VehiclePublicDTO
from backend.infrastructure.database.repositories import (
    BookingRepository,
    DictionaryRepository,
    DriverRepository,
    NewRoutePriceDTO,
    NewRouteStopDTO,
    RouteRepository,
    RouteStopRowDTO,
    TripRepository,
    VehicleRepository,
)
from backend.infrastructure.database.tables import Route, RouteStop, TripStop

_ALREADY_EXISTS_MESSAGE = "рейс из этого маршрута на эту дату уже создан"
_IN_PAST_MESSAGE = "отправление на эту дату уже в прошлом"
_MAX_DATE_WINDOW_DAYS = 400


@dataclass(frozen=True, slots=True)
class _ResyncPlanDTO:
    """What re-applying the route to one particular trip needs to know."""

    version: int
    skipped_positions: tuple[int, ...]
    vehicle_id: UUID
    driver_id: UUID


class RouteService:
    """Manage repeating route templates and turn them into concrete trips.

    Generating a trip only builds a `TripDefinitionDTO`; creating it stays with the trip
    service, so a generated trip goes through exactly the same validation, audit trail
    and booking rules as one typed by hand.

    What this class keeps is the part that needs the database: reading a route, writing its
    children, deciding which of its trips may still be touched. The rules that need only
    numbers live beside it — `reversal` (copying a route, forwards or backwards),
    `generation` (placing its stops on a calendar date) and `roles` (what a stop is for
    inside a run) — where each is reachable by a test that needs no session at all.
    """

    def __init__(self, session: AsyncSession, trips: TripService) -> None:
        """Store the request-scoped database session and the trip service that persists runs."""
        self._session = session
        self._trips = trips

    async def list_routes(
        self,
        *,
        query: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> RouteListResultDTO:
        """Return one alphabetical page of route cards, retired ones only when asked for."""
        routes, total = await RouteRepository.list_page(
            self._session,
            query=query,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
        route_ids = [route.route_id for route in routes]
        stops = await RouteRepository.list_stops_for_routes(self._session, route_ids)
        stops_by_route: dict[UUID, list[RouteStop]] = {route_id: [] for route_id in route_ids}
        for stop in stops:
            stops_by_route[stop.route_id].append(stop)
        vehicles = await VehicleRepository.list_by_ids(
            self._session,
            [route.vehicle_id for route in routes if route.vehicle_id is not None],
        )
        vehicle_names = {vehicle.vehicle_id: vehicle.name for vehicle in vehicles}
        drivers = await DriverRepository.list_by_ids(
            self._session,
            [route.driver_id for route in routes if route.driver_id is not None],
        )
        driver_names = {
            driver.driver_id: full_name(driver.last_name, driver.first_name, driver.middle_name)
            for driver in drivers
        }

        items = []
        for route in routes:
            route_stops = stops_by_route[route.route_id]
            if len(route_stops) < TRIP_MIN_STOPS:
                continue
            first, last = route_stops[0], route_stops[-1]
            if first.departure_time is None or last.arrival_time is None:
                continue
            items.append(
                RouteListItemDTO(
                    route_id=route.route_id,
                    name=route.name,
                    origin=first.name,
                    destination=last.name,
                    departure_time=first.departure_time,
                    arrival_time=last.arrival_time,
                    arrival_day_offset=last.day_offset,
                    stop_count=len(route_stops),
                    total_seats=route.total_seats,
                    is_archived=route.is_archived,
                    vehicle_name=vehicle_names.get(route.vehicle_id) if route.vehicle_id else None,
                    driver_name=driver_names.get(route.driver_id) if route.driver_id else None,
                ),
            )
        return RouteListResultDTO(items=tuple(items), total=total, limit=limit, offset=offset)

    async def get(self, route_id: UUID) -> RouteResultDTO:
        """Return one complete route."""
        route = await self._require_route(route_id)
        return await self._to_result(route)

    async def create(self, command: RouteCreateCommandDTO) -> RouteResultDTO:
        """Create one route with all its stops and prices."""
        definition = command.definition
        await self._require_free_name(definition.name)
        await require_assignable_vehicle(self._session, definition.vehicle_id, current_vehicle_id=None)
        await require_assignable_driver(self._session, definition.driver_id, current_driver_id=None)
        route = await RouteRepository.create(
            self._session,
            name=definition.name,
            total_seats=definition.total_seats,
            vehicle_id=definition.vehicle_id,
            driver_id=definition.driver_id,
        )
        await self._write_children(route.route_id, definition)
        result = await self._to_result(route)
        await record_audit(
            self._session,
            action=AuditAction.ROUTE_CREATED,
            target_type=AuditTargetType.ROUTE,
            target_id=route.route_id,
            before=None,
            after=result,
        )
        return result

    async def update(self, route_id: UUID, command: RouteUpdateCommandDTO) -> RouteResultDTO:
        """Replace a route's content.

        Trips already generated from this route are untouched: they hold their own copies,
        and their sold bookings must keep the terms they were bought under.
        """
        route = await self._require_route(route_id)
        before = await self._to_result(route)
        definition = command.definition
        await self._require_free_name(definition.name, exclude_route_id=route_id)
        await require_assignable_vehicle(
            self._session, definition.vehicle_id, current_vehicle_id=route.vehicle_id
        )
        await require_assignable_driver(
            self._session, definition.driver_id, current_driver_id=route.driver_id
        )
        await RouteRepository.delete_children(self._session, route_id)
        await self._session.flush()
        await self._write_children(route_id, definition)
        await RouteRepository.update_root(
            self._session,
            route,
            name=definition.name,
            total_seats=definition.total_seats,
            vehicle_id=definition.vehicle_id,
            driver_id=definition.driver_id,
        )
        result = await self._to_result(route)
        await record_audit(
            self._session,
            action=AuditAction.ROUTE_UPDATED,
            target_type=AuditTargetType.ROUTE,
            target_id=route_id,
            before=before,
            after=result,
        )
        return result

    async def set_archived(self, route_id: UUID, *, archived: bool) -> RouteResultDTO:
        """Retire a seasonal route or bring it back.

        Archiving is what a dispatcher actually wants when a season ends: the route leaves
        the working list without cutting the link its trips carry, which deletion would.
        """
        route = await self._require_route(route_id)
        before = await self._to_result(route)
        route.is_archived = archived
        await RouteRepository.update_archived(self._session, route)
        result = await self._to_result(route)
        await record_audit(
            self._session,
            action=AuditAction.ROUTE_ARCHIVED,
            target_type=AuditTargetType.ROUTE,
            target_id=route_id,
            before=before,
            after=result,
        )
        return result

    async def delete(self, route_id: UUID) -> None:
        """Delete a route that never produced anything.

        Deleting one that did would cut the link every generated trip carries — the only
        thing that answers which schedule a run grew out of, months later. That case is
        what archiving is for, so it is refused here rather than quietly orphaning history.
        """
        route = await self._require_route(route_id)
        if await TripRepository.route_has_trips(self._session, route_id):
            raise RouteHasTripsError
        before = await self._to_result(route)
        await RouteRepository.delete(self._session, route)
        await record_audit(
            self._session,
            action=AuditAction.ROUTE_DELETED,
            target_type=AuditTargetType.ROUTE,
            target_id=route_id,
            before=before,
        )

    async def duplicate(self, route_id: UUID, command: RouteDuplicateCommandDTO) -> RouteResultDTO:
        """Copy one route, optionally as the run back.

        Reads the source, hands its stops and fares to `reversal` — which owns what
        «backwards» means — and creates the result through `create`, so a copy is validated
        and audited exactly like a route typed by hand.
        """
        source = await self._require_route(route_id)
        rows = await RouteRepository.list_stops(self._session, route_id)
        prices = await RouteRepository.list_prices(self._session, route_id)
        if len(rows) < TRIP_MIN_STOPS:
            raise RouteHasNoStopsError

        stops = reversed_stops(rows) if command.reverse else copied_stops(rows)
        vehicle_id = await keep_assignable_vehicle(self._session, source.vehicle_id)
        driver_id = await keep_assignable_driver(self._session, source.driver_id)
        definition = RouteDefinitionDTO(
            name=command.name,
            stops=stops,
            prices=reversed_prices(prices, len(rows)) if command.reverse else copied_prices(prices),
            total_seats=source.total_seats,
            vehicle_id=vehicle_id,
            driver_id=driver_id,
        )
        return await self.create(RouteCreateCommandDTO(definition=definition))

    async def build_trip_definition(
        self,
        route_id: UUID,
        *,
        travel_date: date,
        skipped_positions: Sequence[int] = (),
    ) -> TripDraftDTO:
        """Materialize a route into a draft trip the dispatcher then finishes for one date.

        ``travel_date`` is the local date the first stop departs on; every other stop is
        placed relative to it using its ``day_offset``. Skipped stops drop out entirely and
        the remaining ones are renumbered, with their prices read straight out of the
        route's matrix — a dropped stop never costs the dispatcher a re-entered fare.

        A draft rather than a definition: the vehicle and the driver come from the route as
        a suggestion, and the route may name neither. Both are required to create the run,
        and the form asks for whatever is missing.
        """
        context = await self._generation_context(route_id, skipped_positions)
        return draft_for(
            context,
            travel_date=travel_date,
            total_seats=context.route.total_seats,
            vehicle_id=context.route.vehicle_id,
            driver_id=context.route.driver_id,
        )

    async def generate_trips(
        self, route_id: UUID, command: RouteTripsGenerateCommandDTO
    ) -> RouteTripsGenerateResultDTO:
        """Create one trip per requested date and report what each date produced.

        A date that already carries a live trip from this route, or whose departure has
        already passed, is skipped rather than failing the batch: the dispatcher asked for
        a month of runs, and losing the other twenty-nine over one bad day helps nobody.
        Every trip is still created through `TripService`, so each one is validated,
        audited and bookable exactly like a hand-typed one.

        Held first, before anything is read: the dates already taken are read once, up front,
        and a second request slipping in between that read and the writes would find none of
        them taken and create the whole month a second time.
        """
        await RouteRepository.lock_trips(self._session, route_id)
        context = await self._generation_context(route_id, command.skipped_positions)
        total_seats = command.total_seats if command.total_seats is not None else context.route.total_seats
        vehicle_id = context.route.vehicle_id if command.inherit_vehicle else command.vehicle_id
        driver_id = context.route.driver_id if command.inherit_driver else command.driver_id
        vehicle_id, driver_id = require_assignment(vehicle_id=vehicle_id, driver_id=driver_id)
        await require_assignable_vehicle(self._session, vehicle_id, current_vehicle_id=None)
        await require_assignable_driver(self._session, driver_id, current_driver_id=None)
        taken = await self._occupied_dates(route_id, command.dates)
        now = datetime.now(UTC)

        created: list[GeneratedTripDTO] = []
        skipped: list[SkippedTripDTO] = []
        for travel_date in command.dates:
            if travel_date in taken:
                skipped.append(
                    SkippedTripDTO(
                        travel_date=travel_date,
                        reason=RouteTripSkipReason.ALREADY_EXISTS,
                        message=_ALREADY_EXISTS_MESSAGE,
                    ),
                )
                continue
            definition = definition_for(
                context,
                travel_date=travel_date,
                total_seats=total_seats,
                vehicle_id=vehicle_id,
                driver_id=driver_id,
            )
            departure_at = definition.stops[0].departure_at
            if departure_at is None or departure_at <= now:
                skipped.append(
                    SkippedTripDTO(
                        travel_date=travel_date,
                        reason=RouteTripSkipReason.IN_PAST,
                        message=_IN_PAST_MESSAGE,
                    ),
                )
                continue
            try:
                trip = await self._trips.create(
                    TripCreateCommandDTO(definition=definition, route_id=route_id)
                )
            except TripValidationError as error:
                skipped.append(
                    SkippedTripDTO(
                        travel_date=travel_date,
                        reason=RouteTripSkipReason.INVALID,
                        message=error.message,
                    ),
                )
                continue
            created.append(
                GeneratedTripDTO(
                    travel_date=travel_date, trip_id=trip.trip_id, departure_at=trip.departure_at
                ),
            )
            taken.add(travel_date)
        return RouteTripsGenerateResultDTO(created=tuple(created), skipped=tuple(skipped))

    async def plan_resync(self, route_id: UUID) -> RouteResyncPlanDTO:
        """Report what re-applying this route would do, before anything is written."""
        updatable, skipped = await self._split_future_trips(route_id)
        return RouteResyncPlanDTO(updatable=tuple(item for item, _ in updatable), skipped=tuple(skipped))

    async def resync_trips(self, route_id: UUID) -> RouteResyncResultDTO:
        """Push the route's current content into its future trips that nobody has booked.

        The dispatcher's mental model is that editing a template fixes the runs made from
        it; the storage model is the opposite, because a sold booking must keep the terms it
        was bought under. This closes the gap where it is safe to close: a future trip with
        no booking history has nothing to protect.

        Everything the template defines is re-applied — capacity and the assigned vehicle
        included; a trip with no bookings has nothing to protect. Each trip keeps its own
        date and its own set of served stops — a run that was generated without
        «Перевальное» does not get it back, because leaving it out was a decision about that
        day, not about the template.

        Takes the same lock generation takes, so re-applying a template and creating from it
        cannot interleave on one route — they read and rewrite the same trips.
        """
        await RouteRepository.lock_trips(self._session, route_id)
        updatable, skipped = await self._split_future_trips(route_id)
        context_cache: dict[tuple[int, ...], GenerationContextDTO] = {}
        updated: list[RouteResyncTripDTO] = []
        failed = list(skipped)

        for item, plan in updatable:
            key = tuple(plan.skipped_positions)
            # Inside the try together with the write, because building the run for this
            # subset can refuse too: a stop promoted to the end of a shorter run needs a fare
            # the full route never had. Left outside, that refusal ended the whole batch —
            # and the runs already rewritten above it stayed rewritten, since an application
            # error is a normal exit as far as the session is concerned.
            try:
                if key not in context_cache:
                    context_cache[key] = await self._generation_context(route_id, plan.skipped_positions)
                route = context_cache[key].route
                await self._trips.update(
                    item.trip_id,
                    TripUpdateCommandDTO(
                        expected_version=plan.version,
                        definition=definition_for(
                            context_cache[key],
                            travel_date=item.travel_date,
                            total_seats=route.total_seats,
                            vehicle_id=route.vehicle_id or plan.vehicle_id,
                            driver_id=route.driver_id or plan.driver_id,
                        ),
                    ),
                )
            except (TripValidationError, TripCannotUpdateError, TripVersionConflictError) as error:
                failed.append(self._resync_skip(item, RouteResyncSkipReason.INVALID, error.message))
                continue
            updated.append(item)

        return RouteResyncResultDTO(updated=tuple(updated), skipped=tuple(failed))

    async def _split_future_trips(
        self,
        route_id: UUID,
    ) -> tuple[list[tuple[RouteResyncTripDTO, _ResyncPlanDTO]], list[RouteResyncSkippedDTO]]:
        """Sort this route's future trips into "can be re-applied" and "left alone, because…"."""
        await self._require_route(route_id)
        rows = await RouteRepository.list_stops(self._session, route_id)
        trips = await TripRepository.list_route_trips(
            self._session, route_id, departing_after=datetime.now(UTC)
        )
        trip_ids = [trip.trip_id for trip in trips]
        stops = await TripRepository.list_stops_for_trips(self._session, trip_ids)
        booked = await BookingRepository.trip_ids_with_bookings(self._session, trip_ids)

        stops_by_trip: dict[UUID, list[TripStop]] = {trip_id: [] for trip_id in trip_ids}
        for stop in stops:
            stops_by_trip[stop.trip_id].append(stop)

        updatable: list[tuple[RouteResyncTripDTO, _ResyncPlanDTO]] = []
        skipped: list[RouteResyncSkippedDTO] = []
        for trip in trips:
            trip_stops = stops_by_trip[trip.trip_id]
            if not trip_stops or trip_stops[0].departure_at is None:
                continue
            item = RouteResyncTripDTO(
                trip_id=trip.trip_id,
                travel_date=self._local_date(trip_stops[0].departure_at),
                departure_at=trip_stops[0].departure_at,
            )
            if trip.trip_id in booked:
                skipped.append(
                    self._resync_skip(
                        item,
                        RouteResyncSkipReason.HAS_BOOKINGS,
                        "по рейсу уже есть брони — правьте его вручную",
                    ),
                )
                continue
            served = self._served_positions(rows, trip_stops)
            if served is None:
                skipped.append(
                    self._resync_skip(
                        item,
                        RouteResyncSkipReason.CUSTOMISED,
                        "остановки рейса правили вручную — они больше не совпадают с маршрутом",
                    ),
                )
                continue
            skipped_positions = tuple(row.stop.position for row in rows if row.stop.position not in served)
            updatable.append(
                (
                    item,
                    _ResyncPlanDTO(
                        version=trip.version,
                        skipped_positions=skipped_positions,
                        vehicle_id=trip.vehicle_id,
                        driver_id=trip.driver_id,
                    ),
                )
            )

        return updatable, skipped

    @staticmethod
    def _served_positions(rows: Sequence[RouteStopRowDTO], trip_stops: Sequence[TripStop]) -> set[int] | None:
        """Map a trip's stops back onto the route's, or say the trip no longer matches it.

        Matching by name rather than by id on purpose: a trip holds copies, not references,
        so identity is the pair the dictionary resolved. A stop the dispatcher added or
        renamed by hand simply will not be found, and that trip is left alone.
        """
        by_name = {normalize_name(row.stop.name): row.stop.position for row in rows}
        served: set[int] = set()
        for stop in trip_stops:
            position = by_name.get(normalize_name(stop.name))
            if position is None:
                return None
            served.add(position)
        return served if len(served) == len(trip_stops) else None

    @staticmethod
    def _resync_skip(
        item: RouteResyncTripDTO, reason: RouteResyncSkipReason, message: str
    ) -> RouteResyncSkippedDTO:
        return RouteResyncSkippedDTO(
            trip_id=item.trip_id,
            travel_date=item.travel_date,
            departure_at=item.departure_at,
            reason=reason,
            message=message,
        )

    async def list_trip_dates(
        self, route_id: UUID, *, date_from: date, date_to: date
    ) -> RouteTripDateListDTO:
        """Return the dates in a window this route already has trips on, cancelled ones included.

        The dispatcher needs to see a cancelled date as *worked on* rather than as free,
        so it is reported with its status instead of being filtered out; only live trips
        actually block a regeneration.
        """
        await self._require_route(route_id)
        if date_to < date_from:
            raise TripValidationError(message="конец периода не может быть раньше начала")
        if (date_to - date_from).days > _MAX_DATE_WINDOW_DAYS:
            raise TripValidationError(message=f"период не может превышать {_MAX_DATE_WINDOW_DAYS} дней")

        departure_from, departure_to = self._window_bounds(date_from, date_to)
        rows = await TripRepository.list_route_trip_dates(
            self._session,
            route_id,
            departure_from=departure_from,
            departure_to=departure_to,
        )
        return RouteTripDateListDTO(
            items=tuple(
                RouteTripDateDTO(
                    travel_date=self._local_date(row.departure_at),
                    trip_id=row.trip_id,
                    departure_at=row.departure_at,
                    status=row.status,
                )
                for row in rows
            ),
        )

    async def _generation_context(
        self,
        route_id: UUID,
        skipped_positions: Sequence[int],
    ) -> GenerationContextDTO:
        """Resolve the surviving stops and their fares once, for any number of dates."""
        route = await self._require_route(route_id)
        rows = await RouteRepository.list_stops(self._session, route_id)
        prices = await RouteRepository.list_prices(self._session, route_id)
        if len(rows) < TRIP_MIN_STOPS:
            raise RouteHasNoStopsError

        skipped = set(skipped_positions)
        kept = tuple(row for row in rows if row.stop.position not in skipped)
        if len(kept) < TRIP_MIN_STOPS:
            raise TripValidationError(message="в рейсе должно остаться хотя бы две остановки")
        roles = generated_roles(kept)
        return GenerationContextDTO(
            route=route,
            kept=kept,
            roles=roles,
            prices=subset_prices(kept, prices, roles),
        )

    async def _occupied_dates(self, route_id: UUID, dates: Sequence[date]) -> set[date]:
        """Return the requested dates that already carry a live trip from this route."""
        departure_from, departure_to = self._window_bounds(min(dates), max(dates))
        rows = await TripRepository.list_route_trip_dates(
            self._session,
            route_id,
            departure_from=departure_from,
            departure_to=departure_to,
        )
        return {self._local_date(row.departure_at) for row in rows if row.status is not TripStatus.CANCELLED}

    @staticmethod
    def _local_date(moment: datetime) -> date:
        """Return the local calendar date a trip departs on — the date it was generated for."""
        return moment.astimezone(LOCAL_TIME_ZONE).date()

    @staticmethod
    def _window_bounds(date_from: date, date_to: date) -> tuple[datetime, datetime]:
        """Convert an inclusive local date range into a half-open UTC departure window."""
        start = datetime.combine(date_from, time.min, tzinfo=LOCAL_TIME_ZONE)
        end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=LOCAL_TIME_ZONE)
        return start.astimezone(UTC), end.astimezone(UTC)

    async def _write_children(self, route_id: UUID, definition: RouteDefinitionDTO) -> None:
        new_stops = [
            await self._new_route_stop(position=position, stop=stop)
            for position, stop in enumerate(definition.stops)
        ]
        await RouteRepository.create_stops(self._session, route_id=route_id, stops=tuple(new_stops))
        await RouteRepository.create_prices(
            self._session,
            route_id=route_id,
            prices=tuple(
                NewRoutePriceDTO(
                    from_position=price.from_position,
                    to_position=price.to_position,
                    amount=price.amount,
                )
                for price in definition.prices
            ),
        )

    async def _new_route_stop(self, *, position: int, stop: RouteStopDefinitionDTO) -> NewRouteStopDTO:
        city = await DictionaryRepository.get_or_create_city(self._session, name=stop.city)
        dictionary_stop = await DictionaryRepository.get_or_create_stop(
            self._session,
            city_id=city.city_id,
            name=stop.stop,
        )
        return NewRouteStopDTO(
            position=position,
            name=compose_stop_name(city.name, dictionary_stop.name),
            city_id=city.city_id,
            stop_id=dictionary_stop.stop_id,
            arrival_time=stop.arrival_time,
            departure_time=stop.departure_time,
            day_offset=stop.day_offset,
            pickup_allowed=stop.pickup_allowed,
            dropoff_allowed=stop.dropoff_allowed,
        )

    async def _to_result(self, route: Route) -> RouteResultDTO:
        rows = await RouteRepository.list_stops(self._session, route.route_id)
        prices = await RouteRepository.list_prices(self._session, route.route_id)
        vehicle = (
            await VehicleRepository.get(self._session, route.vehicle_id)
            if route.vehicle_id is not None
            else None
        )
        driver = (
            await DriverRepository.get(self._session, route.driver_id)
            if route.driver_id is not None
            else None
        )
        return RouteResultDTO(
            route_id=route.route_id,
            name=route.name,
            total_seats=route.total_seats,
            is_archived=route.is_archived,
            vehicle=VehiclePublicDTO.of(vehicle),
            driver=DriverPublicDTO.with_profile(driver),
            stops=tuple(
                RouteStopResultDTO(
                    route_stop_id=row.stop.route_stop_id,
                    position=row.stop.position,
                    name=row.stop.name,
                    city=row.city_name,
                    stop=row.stop_name,
                    arrival_time=row.stop.arrival_time,
                    departure_time=row.stop.departure_time,
                    day_offset=row.stop.day_offset,
                    pickup_allowed=row.stop.pickup_allowed,
                    dropoff_allowed=row.stop.dropoff_allowed,
                )
                for row in rows
            ),
            prices=tuple(
                RoutePriceResultDTO(
                    route_price_id=price.route_price_id,
                    from_position=price.from_position,
                    to_position=price.to_position,
                    amount=price.amount,
                )
                for price in prices
            ),
            created_at=route.created_at,
            updated_at=route.updated_at,
        )

    async def _require_route(self, route_id: UUID) -> Route:
        route = await RouteRepository.get(self._session, route_id)
        if route is None:
            raise RouteNotFoundError
        return route

    async def _require_free_name(self, name: str, *, exclude_route_id: UUID | None = None) -> None:
        existing = await RouteRepository.find_by_name(
            self._session,
            name=name,
            exclude_route_id=exclude_route_id,
        )
        if existing is not None:
            raise RouteNameTakenError(message=f"маршрут «{name.strip()}» уже существует")
