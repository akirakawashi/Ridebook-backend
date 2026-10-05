"""Who drives and what they drive: assigning people to runs, and being in one place at a time."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import AsyncClient, HTTPStatusError, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.application.trips.occupancy import require_free
from backend.infrastructure.database.repositories import TripRepository
from backend.infrastructure.database.repositories.locks import AdvisoryLock, lock_id_for
from tests.conftest import StandInFactory, TripFactory, wait_until_blocked

_MORNING = "2030-09-01T10:00:00Z"
_MIDDAY = "2030-09-01T11:30:00Z"
_AFTERNOON = "2030-09-01T14:00:00Z"


async def _driver(client: AsyncClient, headers: dict[str, str], phone: str = "+79991234567") -> dict:
    response = await client.post(
        "/api/v1/admin/drivers",
        json={
            "definition": {
                "last_name": "Иванов",
                "first_name": "Иван",
                "middle_name": "Иванович",
                "phone": phone,
                "photo": None,
                "is_public": True,
            },
        },
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


async def _vehicle(client: AsyncClient, headers: dict[str, str], plate: str = "х333хх82") -> dict:
    response = await client.post(
        "/api/v1/admin/vehicles",
        json={
            "definition": {
                "name": "Mercedes-Benz Viano",
                "description": "",
                "plate": plate,
                "seats": 8,
                "photos": [],
                "is_public": True,
            },
        },
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


async def test_trip_carries_the_driver_it_was_given(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    driver = await _driver(client, admin_headers)

    trip = await make_trip(driver_id=driver["driver_id"])

    assert trip["driver"]["full_name"] == "Иванов Иван Иванович"
    assert trip["driver"]["phone"] == "+7 999 123-45-67"


async def test_a_trip_cannot_be_created_without_a_driver(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A trip with no driver leaves the passenger without a number exactly when they need one."""
    ordinary = await make_trip()
    definition = {
        "stops": [
            {
                "name": stop["name"],
                "city": stop["city"],
                "stop": stop["stop"],
                "arrival_at": stop["arrival_at"],
                "departure_at": stop["departure_at"],
                "pickup_allowed": stop["pickup_allowed"],
                "dropoff_allowed": stop["dropoff_allowed"],
            }
            for stop in ordinary["stops"]
        ],
        "prices": [
            {
                "from_position": price["from_position"],
                "to_position": price["to_position"],
                "amount": price["amount"],
            }
            for price in ordinary["prices"]
        ],
        "total_seats": 10,
        "vehicle_id": ordinary["vehicle"]["vehicle_id"],
        "driver_id": None,
    }

    refused = await client.post("/api/v1/admin/trips", json={"definition": definition}, headers=admin_headers)

    assert refused.status_code == 422


async def test_the_passenger_is_shown_the_current_number_not_a_copy(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """The phone is copied nowhere: changed in the registry, it changes for the passenger."""
    driver = await _driver(client, admin_headers)
    trip = await make_trip(driver_id=driver["driver_id"])

    await client.put(
        f"/api/v1/admin/drivers/{driver['driver_id']}",
        json={
            "definition": {
                "last_name": "Иванов",
                "first_name": "Иван",
                "middle_name": "Иванович",
                "phone": "+7 900 000-11-22",
                "photo": None,
                "is_public": True,
            },
        },
        headers=admin_headers,
    )

    public = await client.get(f"/api/v1/trips/{trip['trip_id']}")
    assert public.json()["driver"]["phone"] == "+7 900 000-11-22"


async def test_a_retired_driver_cannot_be_put_on_a_new_trip(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    driver = await _driver(client, admin_headers)
    await client.post(
        f"/api/v1/admin/drivers/{driver['driver_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    with pytest.raises(HTTPStatusError) as refused:
        await make_trip(driver_id=driver["driver_id"])

    assert refused.value.response.status_code == 422


async def test_one_driver_cannot_run_two_overlapping_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    stand_in: StandInFactory,
) -> None:
    """One person cannot drive two runs at once: that is not a schedule, it is a typing mistake."""
    driver = await _driver(client, admin_headers)
    await make_trip(driver_id=driver["driver_id"], departure_at=_MORNING)
    spare_vehicle, _ = await stand_in()

    body = {
        "definition": {
            "stops": [
                {
                    "name": "Тула",
                    "city": "Тула",
                    "stop": "Тула",
                    "arrival_at": None,
                    "departure_at": _MIDDAY,
                    "pickup_allowed": True,
                    "dropoff_allowed": False,
                },
                {
                    "name": "Орёл",
                    "city": "Орёл",
                    "stop": "Орёл",
                    "arrival_at": "2030-09-01T13:00:00Z",
                    "departure_at": None,
                    "pickup_allowed": False,
                    "dropoff_allowed": True,
                },
            ],
            "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
            "total_seats": 10,
            "vehicle_id": spare_vehicle,
            "driver_id": driver["driver_id"],
        },
    }
    refused = await client.post("/api/v1/admin/trips", json=body, headers=admin_headers)

    assert refused.status_code == 422
    assert "Иванов Иван Иванович" in refused.json()["error"]["message"]


async def test_the_same_bus_cannot_run_two_overlapping_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """The overlap rule is one rule: there is also only one bus, and it does not split in two either."""
    vehicle = await _vehicle(client, admin_headers)
    await make_trip(vehicle_id=vehicle["vehicle_id"], departure_at=_MORNING)

    with pytest.raises(HTTPStatusError) as refused:
        await make_trip(
            vehicle_id=vehicle["vehicle_id"], departure_at=_MIDDAY, origin="Тула", destination="Орёл"
        )

    assert refused.value.response.status_code == 422
    assert "Mercedes-Benz Viano" in refused.value.response.json()["error"]["message"]


async def test_trips_that_only_touch_are_allowed(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """Arriving at 12:00 and leaving again at 12:00 is an ordinary working day, not a conflict."""
    driver = await _driver(client, admin_headers)
    await make_trip(driver_id=driver["driver_id"], departure_at=_MORNING)

    second = await make_trip(
        driver_id=driver["driver_id"],
        departure_at="2030-09-01T12:00:00Z",
        origin="Казань",
        destination="Москва",
    )

    assert second["driver"]["driver_id"] == driver["driver_id"]


async def test_a_free_driver_takes_the_next_trip(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    driver = await _driver(client, admin_headers)
    await make_trip(driver_id=driver["driver_id"], departure_at=_MORNING)

    later = await make_trip(driver_id=driver["driver_id"], departure_at=_AFTERNOON)

    assert later["driver"]["driver_id"] == driver["driver_id"]


async def test_editing_a_trip_does_not_conflict_with_itself(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A trip always overlaps itself, and the rule has to know that."""
    driver = await _driver(client, admin_headers)
    trip = await make_trip(driver_id=driver["driver_id"], departure_at=_MORNING)

    updated = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        json={
            "expected_version": trip["version"],
            "definition": {
                "stops": _definition_stops(trip),
                "prices": [
                    {
                        "from_position": price["from_position"],
                        "to_position": price["to_position"],
                        "amount": price["amount"],
                    }
                    for price in trip["prices"]
                ],
                "total_seats": 12,
                "vehicle_id": trip["vehicle"]["vehicle_id"],
                "driver_id": driver["driver_id"],
            },
        },
        headers=admin_headers,
    )

    assert updated.status_code == 200
    assert updated.json()["total_seats"] == 12


def _definition_stops(trip: dict) -> list[dict]:
    """Rebuild a trip's stops into the shape the edit form accepts."""
    return [
        {
            "name": stop["name"],
            "city": stop["city"],
            "stop": stop["stop"],
            "arrival_at": stop["arrival_at"],
            "departure_at": stop["departure_at"],
            "pickup_allowed": stop["pickup_allowed"],
            "dropoff_allowed": stop["dropoff_allowed"],
        }
        for stop in trip["stops"]
    ]


async def test_the_occupancy_check_holds_the_bus_and_the_driver_while_it_looks(
    db_engine: AsyncEngine,
    stand_in: StandInFactory,
) -> None:
    """Reading a schedule proves nothing unless nobody may write one in the meantime.

    Two dispatchers saving at once both read a schedule without the other's trip in it —
    an uncommitted insert is invisible to the reader that would have refused it — so both
    are told the bus is free and both write. Nothing in the schema catches that afterwards:
    a trip's window is `min`/`max` over its stops, so there is no column to declare unique
    and no `EXCLUDE` to violate. The lock is the whole of the defence, which is why this
    checks that it is really held rather than that it was really asked for.
    """
    vehicle_id, driver_id = await stand_in()
    starts_at = datetime.now(UTC) + timedelta(days=1)
    lock_ids = [
        lock_id_for(AdvisoryLock.VEHICLE.over(vehicle_id)),
        lock_id_for(AdvisoryLock.DRIVER.over(driver_id)),
    ]

    async with AsyncSession(db_engine) as holder, AsyncSession(db_engine) as rival:
        await require_free(
            holder,
            vehicle_id=UUID(vehicle_id),
            driver_id=UUID(driver_id),
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=2),
        )

        assert await _advisory_locks_held(holder) == 2, "one for the bus and one for the driver, no more"
        assert await _try_locks(rival, lock_ids) == [False, False], "a second dispatcher has to wait"

    async with AsyncSession(db_engine) as after:
        assert await _try_locks(after, lock_ids) == [True, True], "and the end of the work has to let go"


async def _advisory_locks_held(session: AsyncSession) -> int:
    """Count the advisory locks this session is holding right now."""
    stmt = text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()")
    return (await session.execute(stmt)).scalar_one()


async def _try_locks(session: AsyncSession, lock_ids: list[int]) -> list[bool]:
    """Report which of these advisory locks this session could take without waiting."""
    stmt = text("SELECT pg_try_advisory_xact_lock(:lock_id)")
    return [(await session.execute(stmt, {"lock_id": lock_id})).scalar_one() for lock_id in lock_ids]


async def test_editing_a_trip_takes_the_schedule_before_it_takes_the_row(
    client: AsyncClient,
    admin_headers: dict[str, str],
    db_engine: AsyncEngine,
    make_trip: TripFactory,
    stand_in: StandInFactory,
) -> None:
    """Two locks in two orders is a deadlock, and both orders are reachable on one trip.

    Route resync updates a route's trips one after another in a single transaction, so from
    the second trip onwards it already holds the schedule lock and is reaching for a row. A
    dispatcher editing that same trip by hand arrives from the other side. If editing took
    the row first, the two would hold what the other wants and PostgreSQL would shoot one of
    them — as a 503, because a deadlock arrives as an `OperationalError`.

    Here the resync side is played by a session holding the schedule lock, and the hand edit
    is the real endpoint.
    """
    vehicle_id, driver_id = await stand_in()
    trip = await make_trip(seats=5, vehicle_id=vehicle_id, driver_id=driver_id)

    async def edit() -> Response:
        return await client.put(
            f"/api/v1/admin/trips/{trip['trip_id']}",
            json={"expected_version": trip["version"], "definition": _unchanged_definition(trip)},
            headers=admin_headers,
        )

    async with AsyncSession(db_engine) as resync:
        await TripRepository.lock_schedule(resync, vehicle_id=UUID(vehicle_id), driver_id=UUID(driver_id))
        editing = asyncio.ensure_future(edit())
        await wait_until_blocked(resync)

        # The step that used to deadlock: the hand edit is already waiting, and if it were
        # waiting while holding this row, neither side could move.
        await TripRepository.get(resync, UUID(trip["trip_id"]), for_update=True)

    assert (await editing).status_code == 200


def _unchanged_definition(trip: dict) -> dict:
    """Send the trip back exactly as it is: this test is about locks, not about content."""
    return {
        "stops": _definition_stops(trip),
        "prices": [
            {
                "from_position": price["from_position"],
                "to_position": price["to_position"],
                "amount": price["amount"],
            }
            for price in trip["prices"]
        ],
        "total_seats": trip["total_seats"],
        "vehicle_id": trip["vehicle"]["vehicle_id"],
        "driver_id": trip["driver"]["driver_id"],
    }
