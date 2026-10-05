"""Persistence queries for the city and stop dictionary trip stops are built from."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, case, delete, func, or_, update
from sqlalchemy import select as sa_select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, select

from backend.application.types.enums import TripStatus
from backend.application.types.naming import normalize_name
from backend.infrastructure.database.tables import City, RouteStop, Stop, Trip, TripStop
from backend.infrastructure.database.types.search import contains_pattern, starts_with_pattern


def _still_running(reachable_after: datetime) -> ColumnElement[bool]:
    """Match a stop a passenger can still be carried from or to, for filtering the dictionary.

    A stop of a trip already past it drops out on its own: once the vehicle has left, that
    city is no longer somewhere this trip can pick anyone up.
    """
    return and_(
        col(Trip.status) == TripStatus.SCHEDULED,
        or_(
            col(TripStop.departure_at) > reachable_after,
            col(TripStop.arrival_at) > reachable_after,
        ),
    )


def _distinct_count(owner: Mapped[UUID], condition: ColumnElement[bool]) -> ColumnElement[int]:
    """How many distinct owners match, as a scalar subquery to be selected alongside others."""
    return sa_select(func.count(func.distinct(owner))).where(condition).scalar_subquery()


def _city_referenced() -> ColumnElement[bool]:
    """Whether any trip or route stands on this city, for the correlated listing query.

    The listing needs it per row to say up front which entries can be cleared away, so it
    is an EXISTS rather than a count: nothing here cares how many, only whether any.
    """
    return or_(
        sa_select(1).where(col(TripStop.city_id) == col(City.city_id)).correlate(City).exists(),
        sa_select(1).where(col(RouteStop.city_id) == col(City.city_id)).correlate(City).exists(),
    )


def _stop_referenced() -> ColumnElement[bool]:
    """Whether any trip or route stands on this stop, for the correlated listing query."""
    return or_(
        sa_select(1).where(col(TripStop.stop_id) == col(Stop.stop_id)).correlate(Stop).exists(),
        sa_select(1).where(col(RouteStop.stop_id) == col(Stop.stop_id)).correlate(Stop).exists(),
    )


@dataclass(frozen=True, slots=True)
class CitySuggestionDTO:
    """One autocomplete hit: the city to search by, plus the stop that led to it."""

    city_name: str
    stop_name: str | None


@dataclass(frozen=True, slots=True)
class CityRowDTO:
    """One dictionary city with how many stops hang off it."""

    city_id: UUID
    name: str
    stop_count: int
    in_use: bool


@dataclass(frozen=True, slots=True)
class StopRowDTO:
    """One dictionary stop of a city, and whether anything stands on it."""

    stop_id: UUID
    city_id: UUID
    name: str
    in_use: bool


@dataclass(frozen=True, slots=True)
class EntryUsageDTO:
    """How many trips and routes stand on one dictionary entry."""

    trips: int
    routes: int

    @property
    def is_used(self) -> bool:
        """Whether anything at all references the entry."""
        return bool(self.trips or self.routes)


@dataclass(frozen=True, slots=True)
class CitySummaryDTO:
    """Everything a single city's card needs beyond its own name."""

    stop_count: int
    usage: EntryUsageDTO


@dataclass(frozen=True, slots=True)
class LabelledStopDTO:
    """One dictionary stop together with the city it belongs to, ready to be relabelled."""

    stop_id: UUID
    city_name: str
    stop_name: str


class DictionaryRepository:
    """Resolve and search cities and their stops."""

    @staticmethod
    async def list_cities(
        session: AsyncSession,
        *,
        query: str | None,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[CityRowDTO], int]:
        """Return one alphabetical page of cities with their stop counts, and the total."""
        conditions = []
        if query and query.strip():
            contains = contains_pattern(normalize_name(query))
            conditions.append(col(City.name_key).like(contains, escape="\\"))

        total = await session.scalar(sa_select(func.count()).select_from(City).where(*conditions)) or 0
        stmt = (
            sa_select(
                col(City.city_id).label("city_id"),
                col(City.name).label("name"),
                func.count(col(Stop.stop_id)).label("stop_count"),
                _city_referenced().label("in_use"),
            )
            .select_from(City)
            .outerjoin(Stop, col(Stop.city_id) == col(City.city_id))
            .where(*conditions)
            .group_by(col(City.city_id), col(City.name))
            .order_by(col(City.name_key))
            .limit(limit)
            .offset(offset)
        )
        rows = (await session.execute(stmt)).all()
        cities = tuple(
            CityRowDTO(
                city_id=row.city_id,
                name=str(row.name),
                stop_count=int(row.stop_count),
                in_use=bool(row.in_use),
            )
            for row in rows
        )
        return cities, total

    @staticmethod
    async def get_city(session: AsyncSession, city_id: UUID) -> City | None:
        """Return one city by id."""
        return await session.get(City, city_id)

    @staticmethod
    async def list_stops_of_city(session: AsyncSession, city_id: UUID) -> Sequence[StopRowDTO]:
        """Return every stop of one city, alphabetically, saying which ones are in use."""
        stmt = (
            sa_select(
                col(Stop.stop_id).label("stop_id"),
                col(Stop.city_id).label("city_id"),
                col(Stop.name).label("name"),
                _stop_referenced().label("in_use"),
            )
            .select_from(Stop)
            .where(col(Stop.city_id) == city_id)
            .order_by(col(Stop.name_key))
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            StopRowDTO(stop_id=row.stop_id, city_id=row.city_id, name=str(row.name), in_use=bool(row.in_use))
            for row in rows
        )

    @staticmethod
    async def create_city(session: AsyncSession, *, name: str) -> City | None:
        """Insert one city, or return ``None`` when an equal name already exists.

        ``ON CONFLICT DO NOTHING`` rather than a lookup followed by an insert: two dispatchers
        adding the same city at once would both find nothing and both insert, and the loser
        would get an integrity error that takes the whole request down with a 500 instead of
        the duplicate-name refusal this returns. Here the loser simply gets nothing back.
        """
        city_name = name.strip()
        created = await session.execute(
            pg_insert(City)
            .values(city_id=uuid4(), name=city_name, name_key=normalize_name(city_name))
            .on_conflict_do_nothing(index_elements=[col(City.name_key)])
            .returning(City),
        )
        return created.scalars().first()

    @staticmethod
    async def create_stop(session: AsyncSession, *, city_id: UUID, name: str) -> Stop | None:
        """Insert one stop into a city, or return ``None`` when an equal name already exists there.

        Race-safe the same way `create_city` is, against the per-city uniqueness of the name.
        """
        stop_name = name.strip()
        created = await session.execute(
            pg_insert(Stop)
            .values(
                stop_id=uuid4(),
                city_id=city_id,
                name=stop_name,
                name_key=normalize_name(stop_name),
            )
            .on_conflict_do_nothing(index_elements=[col(Stop.city_id), col(Stop.name_key)])
            .returning(Stop),
        )
        return created.scalars().first()

    @staticmethod
    async def get_stop(session: AsyncSession, stop_id: UUID) -> Stop | None:
        """Return one stop by id."""
        return await session.get(Stop, stop_id)

    @staticmethod
    async def rename_city(session: AsyncSession, city: City, *, name: str) -> City | None:
        """Rename one city, or return ``None`` when another entry already carries that name.

        Trips and routes hold the city by id, so nothing has to be moved: the rename
        reaches every run that stands on it, including what passengers search by.
        """
        city_name = name.strip()
        clash = await DictionaryRepository._find_city(session, name=city_name)
        if clash is not None and clash.city_id != city.city_id:
            return None
        city.name = city_name
        city.name_key = normalize_name(city_name)
        session.add(city)
        await session.flush()
        return city

    @staticmethod
    async def rename_stop(session: AsyncSession, stop: Stop, *, name: str) -> Stop | None:
        """Rename one stop, or return ``None`` when its city already holds that name."""
        stop_name = name.strip()
        clash = await DictionaryRepository.find_stop(session, city_id=stop.city_id, name=stop_name)
        if clash is not None and clash.stop_id != stop.stop_id:
            return None
        stop.name = stop_name
        stop.name_key = normalize_name(stop_name)
        session.add(stop)
        await session.flush()
        return stop

    @staticmethod
    async def city_summary(session: AsyncSession, city_id: UUID) -> CitySummaryDTO:
        """Return one city's stop count and what stands on it, in a single round trip."""
        stmt = sa_select(
            sa_select(func.count()).select_from(Stop).where(col(Stop.city_id) == city_id).scalar_subquery(),
            _distinct_count(col(TripStop.trip_id), col(TripStop.city_id) == city_id),
            _distinct_count(col(RouteStop.route_id), col(RouteStop.city_id) == city_id),
        )
        stop_count, trips, routes = (await session.execute(stmt)).one()
        return CitySummaryDTO(stop_count=stop_count, usage=EntryUsageDTO(trips=trips, routes=routes))

    @staticmethod
    async def stop_usage(session: AsyncSession, stop_id: UUID) -> EntryUsageDTO:
        """Return what stands on one stop, in a single round trip."""
        stmt = sa_select(
            _distinct_count(col(TripStop.trip_id), col(TripStop.stop_id) == stop_id),
            _distinct_count(col(RouteStop.route_id), col(RouteStop.stop_id) == stop_id),
        )
        trips, routes = (await session.execute(stmt)).one()
        return EntryUsageDTO(trips=trips, routes=routes)

    @staticmethod
    async def delete_city(session: AsyncSession, city: City) -> None:
        """Remove one city together with the stops that belong to it.

        Its stops go too: a city nothing stands on cannot have stops anything stands on,
        and leaving them behind would orphan them where nothing can ever reach them again.
        """
        await session.execute(delete(Stop).where(col(Stop.city_id) == city.city_id))
        await session.delete(city)
        await session.flush()

    @staticmethod
    async def delete_stop(session: AsyncSession, stop: Stop) -> None:
        """Remove one stop."""
        await session.delete(stop)
        await session.flush()

    @staticmethod
    async def labelled_stops(session: AsyncSession, *, city_id: UUID) -> Sequence[LabelledStopDTO]:
        """Return every stop of one city with its city name, for rebuilding stored labels."""
        stmt = (
            sa_select(
                col(Stop.stop_id).label("stop_id"),
                col(City.name).label("city_name"),
                col(Stop.name).label("stop_name"),
            )
            .select_from(Stop)
            .join(City, col(City.city_id) == col(Stop.city_id))
            .where(col(Stop.city_id) == city_id)
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            LabelledStopDTO(stop_id=row.stop_id, city_name=str(row.city_name), stop_name=str(row.stop_name))
            for row in rows
        )

    @staticmethod
    async def relabel_stops(session: AsyncSession, labels: Mapping[UUID, str]) -> None:
        """Write rebuilt labels onto every trip and route stop pointing at these stops.

        The label is a cache of the dictionary, so a rename has to refresh it. It arrives
        already composed: the rule that joins a city and a point lives in the application
        layer, and rebuilding it in SQL would make the database the second place that
        decides how a stop reads.

        One statement per table whatever the number of stops — a city renamed with twenty
        points must not become forty round trips.
        """
        if not labels:
            return
        for table, column in ((TripStop, TripStop.stop_id), (RouteStop, RouteStop.stop_id)):
            await session.execute(
                update(table)
                .where(col(column).in_(labels.keys()))
                .values(name=case(*((col(column) == stop_id, label) for stop_id, label in labels.items())))
                # The session holds none of these rows, so it has nothing to synchronize.
                .execution_options(synchronize_session=False),
            )
        await session.flush()

    @staticmethod
    async def list_city_suggestions(
        session: AsyncSession,
        *,
        query: str,
        limit: int,
        reachable_after: datetime | None = None,
    ) -> Sequence[CitySuggestionDTO]:
        """Return distinct cities matching a partial query by their own name or by any of their stops.

        ``reachable_after`` narrows the answer to cities a passenger can actually leave from
        or arrive at right now. Without it the whole dictionary is offered, which is what a
        dispatcher building a route into a city with no trips yet needs — and what a
        passenger must never see, since a typo left behind in the dictionary would otherwise
        sit in their menu forever.
        """
        contains = contains_pattern(normalize_name(query))
        starts_with = starts_with_pattern(normalize_name(query))
        city_name = col(City.name_key)
        stop_name = col(Stop.name_key)
        city_matches = city_name.like(contains, escape="\\")
        stop_matches = stop_name.like(contains, escape="\\")
        matched_stop = case((and_(stop_matches, ~city_matches), col(Stop.name)), else_=None)
        rank = func.min(case((city_name.like(starts_with, escape="\\"), 0), (city_matches, 1), else_=2))
        conditions: list[ColumnElement[bool]] = [or_(city_matches, stop_matches)]
        if reachable_after is not None:
            conditions.append(
                sa_select(1)
                .select_from(TripStop)
                .join(Trip, col(Trip.trip_id) == col(TripStop.trip_id))
                .where(col(TripStop.city_id) == col(City.city_id), _still_running(reachable_after))
                .correlate(City)
                .exists(),
            )
        stmt = (
            sa_select(
                col(City.name).label("city_name"),
                func.min(matched_stop).label("stop_name"),
            )
            .select_from(City)
            .outerjoin(Stop, col(Stop.city_id) == col(City.city_id))
            .where(*conditions)
            .group_by(col(City.city_id), col(City.name))
            .order_by(rank, city_name)
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            CitySuggestionDTO(
                city_name=str(row.city_name),
                stop_name=None if row.stop_name is None else str(row.stop_name),
            )
            for row in rows
        )

    @staticmethod
    async def list_stop_suggestions(
        session: AsyncSession,
        *,
        city: str,
        query: str,
        limit: int,
        reachable_after: datetime | None = None,
    ) -> Sequence[str]:
        """Return stop names inside one city matching a partial query.

        Scoped by city on purpose: «Симферополь (Ашан)» and «Севастополь (Ашан)» are two
        different places, and offering one while the dispatcher is filling in the other
        is exactly how duplicates get created. ``reachable_after`` narrows it further to
        points a passenger can still be picked up at or dropped off at.
        """
        contains = contains_pattern(normalize_name(query))
        starts_with = starts_with_pattern(normalize_name(query))
        stop_name = col(Stop.name_key)
        conditions: list[ColumnElement[bool]] = [
            col(City.name_key) == normalize_name(city),
            stop_name.like(contains, escape="\\"),
        ]
        if reachable_after is not None:
            conditions.append(
                sa_select(1)
                .select_from(TripStop)
                .join(Trip, col(Trip.trip_id) == col(TripStop.trip_id))
                .where(col(TripStop.stop_id) == col(Stop.stop_id), _still_running(reachable_after))
                .correlate(Stop)
                .exists(),
            )
        stmt = (
            sa_select(col(Stop.name).label("name"))
            .select_from(Stop)
            .join(City, col(City.city_id) == col(Stop.city_id))
            .where(*conditions)
            .order_by(case((stop_name.like(starts_with, escape="\\"), 0), else_=1), stop_name)
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        return tuple(str(row.name) for row in rows)

    @staticmethod
    async def get_or_create_city(session: AsyncSession, *, name: str) -> City:
        """Resolve one city by its normalized name, creating it if absent."""
        city_name = name.strip()
        city = await DictionaryRepository._find_city(session, name=city_name)
        if city is not None:
            return city
        await session.execute(
            pg_insert(City)
            .values(city_id=uuid4(), name=city_name, name_key=normalize_name(city_name))
            .on_conflict_do_nothing(),
        )
        city = await DictionaryRepository._find_city(session, name=city_name)
        if city is None:  # pragma: no cover — the insert above guarantees a row
            msg = f"city {city_name!r} vanished right after it was created"
            raise RuntimeError(msg)
        return city

    @staticmethod
    async def get_or_create_stop(session: AsyncSession, *, city_id: UUID, name: str) -> Stop:
        """Resolve one stop by its city and normalized name, creating it if absent."""
        stop_name = name.strip()
        stop = await DictionaryRepository.find_stop(session, city_id=city_id, name=stop_name)
        if stop is not None:
            return stop
        await session.execute(
            pg_insert(Stop)
            .values(stop_id=uuid4(), city_id=city_id, name=stop_name, name_key=normalize_name(stop_name))
            .on_conflict_do_nothing(),
        )
        stop = await DictionaryRepository.find_stop(session, city_id=city_id, name=stop_name)
        if stop is None:  # pragma: no cover — the insert above guarantees a row
            msg = f"stop {stop_name!r} vanished right after it was created"
            raise RuntimeError(msg)
        return stop

    @staticmethod
    async def _find_city(session: AsyncSession, *, name: str) -> City | None:
        stmt = select(City).where(col(City.name_key) == normalize_name(name)).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def find_stop(session: AsyncSession, *, city_id: UUID, name: str) -> Stop | None:
        """Return the stop of one city carrying this name, under the dictionary's own folding."""
        stmt = (
            select(Stop)
            .where(
                col(Stop.city_id) == city_id,
                col(Stop.name_key) == normalize_name(name),
            )
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()
