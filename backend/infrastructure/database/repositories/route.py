"""Persistence queries for repeating route templates."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from backend.application.types.naming import normalize_name
from backend.infrastructure.database.repositories.locks import AdvisoryLock, advisory_xact_lock
from backend.infrastructure.database.tables import City, Route, RoutePrice, RouteStop, Stop
from backend.infrastructure.database.types.search import contains_pattern


@dataclass(frozen=True, slots=True)
class NewRouteStopDTO:
    """Persistence payload for one route stop, already resolved against the dictionary."""

    position: int
    name: str
    city_id: UUID
    stop_id: UUID
    arrival_time: time | None
    departure_time: time | None
    day_offset: int
    pickup_allowed: bool
    dropoff_allowed: bool


@dataclass(frozen=True, slots=True)
class NewRoutePriceDTO:
    """Persistence payload for one cell of a route's OD matrix."""

    from_position: int
    to_position: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class RouteStopRowDTO:
    """One route stop together with the dictionary names behind it."""

    stop: RouteStop
    city_name: str
    stop_name: str


class RouteRepository:
    """Load and persist route templates."""

    @staticmethod
    async def lock_trips(session: AsyncSession, route_id: UUID) -> None:
        """Serialize everything that makes or re-makes this route's trips.

        «One trip per route per date» has nowhere to be declared: a trip's date is not a
        column but `min(departure_at)` over its stops, so the only thing standing between two
        simultaneous generations and two identical trips is that they take turns.
        """
        await advisory_xact_lock(session, AdvisoryLock.ROUTE.over(route_id))

    @staticmethod
    async def get(session: AsyncSession, route_id: UUID) -> Route | None:
        """Return one route by id."""
        return await session.get(Route, route_id)

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        query: str | None,
        include_archived: bool = False,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[Route], int]:
        """Return one alphabetical page of routes and the total behind the filter."""
        conditions = []
        if query and query.strip():
            contains = contains_pattern(normalize_name(query))
            conditions.append(col(Route.name_key).like(contains, escape="\\"))
        if not include_archived:
            conditions.append(col(Route.is_archived).is_(False))

        total = await session.scalar(sa_select(func.count()).select_from(Route).where(*conditions)) or 0
        stmt = (
            select(Route)
            .where(*conditions)
            .order_by(col(Route.is_archived), col(Route.name_key))
            .limit(limit)
            .offset(offset)
        )
        routes = tuple((await session.execute(stmt)).scalars().all())
        return routes, total

    @staticmethod
    async def list_stops(session: AsyncSession, route_id: UUID) -> Sequence[RouteStopRowDTO]:
        """Return one route's ordered stops with their dictionary names."""
        stmt = (
            sa_select(RouteStop, col(City.name).label("city_name"), col(Stop.name).label("stop_name"))
            .select_from(RouteStop)
            .join(City, col(City.city_id) == col(RouteStop.city_id))
            .join(Stop, col(Stop.stop_id) == col(RouteStop.stop_id))
            .where(col(RouteStop.route_id) == route_id)
            .order_by(col(RouteStop.position))
        )
        rows = (await session.execute(stmt)).all()
        return tuple(
            RouteStopRowDTO(stop=row[0], city_name=str(row.city_name), stop_name=str(row.stop_name))
            for row in rows
        )

    @staticmethod
    async def list_stops_for_routes(session: AsyncSession, route_ids: Sequence[UUID]) -> Sequence[RouteStop]:
        """Return ordered stops for a batch of routes, for building list cards."""
        if not route_ids:
            return ()
        stmt = (
            select(RouteStop)
            .where(col(RouteStop.route_id).in_(route_ids))
            .order_by(col(RouteStop.route_id), col(RouteStop.position))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def list_prices(session: AsyncSession, route_id: UUID) -> Sequence[RoutePrice]:
        """Return one route's full OD price matrix."""
        stmt = (
            select(RoutePrice)
            .where(col(RoutePrice.route_id) == route_id)
            .order_by(col(RoutePrice.from_position), col(RoutePrice.to_position))
        )
        return tuple((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def find_by_name(
        session: AsyncSession, *, name: str, exclude_route_id: UUID | None = None
    ) -> Route | None:
        """Return a route holding an equal name, ignoring the one being renamed."""
        stmt = select(Route).where(col(Route.name_key) == normalize_name(name))
        if exclude_route_id is not None:
            stmt = stmt.where(col(Route.route_id) != exclude_route_id)
        return (await session.execute(stmt.limit(1))).scalar_one_or_none()

    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        name: str,
        total_seats: int,
        vehicle_id: UUID | None = None,
        driver_id: UUID | None = None,
    ) -> Route:
        """Insert one route root."""
        route = Route(
            name=name.strip(),
            name_key=normalize_name(name),
            total_seats=total_seats,
            vehicle_id=vehicle_id,
            driver_id=driver_id,
        )
        session.add(route)
        await session.flush()
        return route

    @staticmethod
    async def update_root(
        session: AsyncSession,
        route: Route,
        *,
        name: str,
        total_seats: int,
        vehicle_id: UUID | None,
        driver_id: UUID | None,
    ) -> Route:
        """Update the route's own fields."""
        route.name = name.strip()
        route.name_key = normalize_name(name)
        route.total_seats = total_seats
        route.vehicle_id = vehicle_id
        route.driver_id = driver_id
        session.add(route)
        await session.flush()
        await session.refresh(route)
        return route

    @staticmethod
    async def create_stops(
        session: AsyncSession,
        *,
        route_id: UUID,
        stops: Sequence[NewRouteStopDTO],
    ) -> Sequence[RouteStop]:
        """Insert all ordered stops of a route."""
        records = [
            RouteStop(
                route_id=route_id,
                position=stop.position,
                city_id=stop.city_id,
                stop_id=stop.stop_id,
                name=stop.name,
                arrival_time=stop.arrival_time,
                departure_time=stop.departure_time,
                day_offset=stop.day_offset,
                pickup_allowed=stop.pickup_allowed,
                dropoff_allowed=stop.dropoff_allowed,
            )
            for stop in stops
        ]
        session.add_all(records)
        await session.flush()
        return tuple(records)

    @staticmethod
    async def create_prices(
        session: AsyncSession,
        *,
        route_id: UUID,
        prices: Sequence[NewRoutePriceDTO],
    ) -> Sequence[RoutePrice]:
        """Insert every cell of a route's OD matrix."""
        records = [
            RoutePrice(
                route_id=route_id,
                from_position=price.from_position,
                to_position=price.to_position,
                amount=price.amount,
            )
            for price in prices
        ]
        session.add_all(records)
        await session.flush()
        return tuple(records)

    @staticmethod
    async def delete_children(session: AsyncSession, route_id: UUID) -> None:
        """Delete a route's stops and prices before they are rewritten."""
        await session.execute(delete(RoutePrice).where(col(RoutePrice.route_id) == route_id))
        await session.execute(delete(RouteStop).where(col(RouteStop.route_id) == route_id))

    @staticmethod
    async def update_archived(session: AsyncSession, route: Route) -> Route:
        """Persist a route's retirement flag."""
        session.add(route)
        await session.flush()
        await session.refresh(route)
        return route

    @staticmethod
    async def delete(session: AsyncSession, route: Route) -> None:
        """Delete one route; generated trips keep their own copies and survive."""
        await session.delete(route)
        await session.flush()
