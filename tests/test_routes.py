"""Route templates and the trips generated from them."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import uuid4

from httpx import AsyncClient, Response

from backend.application.types.constants import LOCAL_TIME_ZONE
from tests.conftest import BookFactory, StandInFactory, captured_statements

FUTURE_DATE = "2030-09-01"


def _stop(
    city: str,
    *,
    arrival: str | None,
    departure: str | None,
    day_offset: int = 0,
    stop: str | None = None,
    **flags: bool,
) -> dict:
    return {
        "city": city,
        "stop": stop or city,
        "arrival_time": arrival,
        "departure_time": departure,
        "day_offset": day_offset,
        "pickup_allowed": flags.get("pickup", True),
        "dropoff_allowed": flags.get("dropoff", True),
    }


def _prices(stops: list[dict], amount: str = "100.00") -> list[dict]:
    """Price every pair the route can actually sell.

    Not every `i < j`: nobody alights at a pickup-only stop and nobody boards at a
    dropoff-only one, and the API refuses such a fare as surplus.
    """
    return [
        {"from_position": origin, "to_position": destination, "amount": amount}
        for origin in range(len(stops) - 1)
        if stops[origin]["pickup_allowed"]
        for destination in range(origin + 1, len(stops))
        if stops[destination]["dropoff_allowed"]
    ]


def _definition(name: str = "Симферополь → Ялта", stops: list[dict] | None = None, seats: int = 20) -> dict:
    stops = stops or [
        _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
        _stop("Алушта", arrival="09:00:00", departure="09:10:00"),
        _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
    ]
    return {"name": name, "stops": stops, "prices": _prices(stops), "total_seats": seats}


def _minutes(clock: str, day_offset: int) -> int:
    """A position on a minute axis that includes the day, so durations can cross midnight."""
    hours, minutes, _ = clock.split(":")
    return day_offset * 24 * 60 + int(hours) * 60 + int(minutes)


def _future_dates(count: int, *, start_in_days: int = 30) -> list[str]:
    """Return consecutive local dates far enough ahead that departure is always in the future."""
    first = (datetime.now(UTC) + timedelta(days=start_in_days)).date()
    return [(first + timedelta(days=offset)).isoformat() for offset in range(count)]


_SERIAL = count(1)


async def _stand_in_pair(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    """Register a bus and a driver this route can hand down to the runs made from it."""
    number = next(_SERIAL)
    vehicle = await client.post(
        "/api/v1/admin/vehicles",
        json={
            "definition": {
                "name": f"Маршрутный автобус {number}",
                "description": "",
                "plate": f"р{number:03d}рр77",
                "seats": 20,
                "photos": [],
                "is_public": False,
            },
        },
        headers=headers,
    )
    vehicle.raise_for_status()
    driver = await client.post(
        "/api/v1/admin/drivers",
        json={
            "definition": {
                "last_name": "Маршрутный",
                "first_name": "Водитель",
                "middle_name": f"№{number}",
                "phone": f"+78{number:09d}",
                "photo": None,
                "is_public": False,
            },
        },
        headers=headers,
    )
    driver.raise_for_status()
    return str(vehicle.json()["vehicle_id"]), str(driver.json()["driver_id"])


async def _create_route(client: AsyncClient, headers: dict[str, str], definition: dict | None = None) -> dict:
    """Create a route, giving it a bus and a driver unless the test names its own.

    A route is allowed to name neither — it is a schedule template. The runs generated from
    it are not, so a route with nothing to hand down cannot produce a batch, and almost
    every test here is about something else.
    """
    definition = definition or _definition()
    if definition.get("vehicle_id") is None or definition.get("driver_id") is None:
        vehicle_id, driver_id = await _stand_in_pair(client, headers)
        definition = {
            **definition,
            "vehicle_id": definition.get("vehicle_id") or vehicle_id,
            "driver_id": definition.get("driver_id") or driver_id,
        }
    response = await client.post(
        "/api/v1/admin/routes",
        json={"definition": definition},
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


async def test_route_is_created_and_listed(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    route = await _create_route(client, admin_headers)

    assert [stop["name"] for stop in route["stops"]] == ["Симферополь", "Алушта", "Ялта"]
    assert len(route["prices"]) == 3

    listing = await client.get("/api/v1/admin/routes", headers=admin_headers)
    assert listing.status_code == 200
    [item] = listing.json()["items"]
    assert item["origin"] == "Симферополь"
    assert item["destination"] == "Ялта"
    assert item["departure_time"] == "08:00:00"
    assert item["stop_count"] == 3


async def test_route_name_must_be_unique(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    await _create_route(client, admin_headers)

    duplicate = await client.post(
        "/api/v1/admin/routes",
        json={"definition": _definition(name="симферополь → ялта")},
        headers=admin_headers,
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "ROUTE_NAME_TAKEN"


async def test_draft_places_route_times_on_the_chosen_date(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE},
        headers=admin_headers,
    )

    assert draft.status_code == 200
    stops = draft.json()["stops"]
    assert len(stops) == 3
    assert stops[0]["departure_at"].startswith("2030-09-01T05:00:00")
    assert stops[0]["arrival_at"] is None
    assert stops[-1]["departure_at"] is None
    assert stops[-1]["arrival_at"].startswith("2030-09-01T07:00:00")
    assert draft.json()["total_seats"] == 20


async def test_night_route_arrives_on_the_next_day(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The run leaves at 23:40 and arrives at 06:10 the next morning."""
    night = _definition(
        name="Ночной Симферополь → Керчь",
        stops=[
            _stop("Симферополь", arrival=None, departure="23:40:00", dropoff=False),
            _stop("Керчь", arrival="06:10:00", departure=None, day_offset=1, pickup=False),
        ],
    )
    route = await _create_route(client, admin_headers, night)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE},
        headers=admin_headers,
    )

    assert draft.status_code == 200
    stops = draft.json()["stops"]
    assert stops[0]["departure_at"].startswith("2030-09-01T20:40:00")
    assert stops[1]["arrival_at"].startswith("2030-09-02T03:10:00")


async def test_night_route_without_day_offset_is_rejected(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    broken = _definition(
        name="Сломанный ночной",
        stops=[
            _stop("Симферополь", arrival=None, departure="23:40:00", dropoff=False),
            _stop("Керчь", arrival="06:10:00", departure=None, pickup=False),
        ],
    )

    response = await client.post("/api/v1/admin/routes", json={"definition": broken}, headers=admin_headers)

    assert response.status_code == 422
    assert "смещение дня" in response.json()["error"]["message"]


async def test_skipped_stop_drops_out_and_keeps_its_prices(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE, "skip": 1},
        headers=admin_headers,
    )

    assert draft.status_code == 200
    body = draft.json()
    assert [stop["name"] for stop in body["stops"]] == ["Симферополь", "Ялта"]
    assert body["prices"] == [{"from_position": 0, "to_position": 1, "amount": "100.00"}]


async def test_skipping_an_endpoint_moves_the_schedule_edge(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """An intermediate stop promoted to last reports an arrival time and nothing else."""
    route = await _create_route(client, admin_headers)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE, "skip": 2},
        headers=admin_headers,
    )

    assert draft.status_code == 200
    stops = draft.json()["stops"]
    assert [stop["name"] for stop in stops] == ["Симферополь", "Алушта"]
    assert stops[-1]["departure_at"] is None
    assert stops[-1]["arrival_at"].startswith("2030-09-01T06:00:00")


async def test_draft_needs_at_least_two_stops(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    route = await _create_route(client, admin_headers)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params=[("date", FUTURE_DATE), ("skip", 0), ("skip", 1)],
        headers=admin_headers,
    )

    assert draft.status_code == 422


async def test_draft_becomes_a_trip_linked_to_its_route(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    travel_date = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": travel_date},
        headers=admin_headers,
    )
    assert draft.status_code == 200

    created = await client.post(
        "/api/v1/admin/trips",
        json={"definition": draft.json(), "route_id": route["route_id"]},
        headers=admin_headers,
    )

    assert created.status_code == 200
    trip = created.json()
    assert trip["origin"] == "Симферополь"
    assert trip["destination"] == "Ялта"
    assert len(trip["stops"]) == 3


async def test_editing_a_route_leaves_generated_trips_alone(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    travel_date = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    draft = (
        await client.get(
            f"/api/v1/admin/routes/{route['route_id']}/draft",
            params={"date": travel_date},
            headers=admin_headers,
        )
    ).json()
    trip = (
        await client.post(
            "/api/v1/admin/trips",
            json={"definition": draft, "route_id": route["route_id"]},
            headers=admin_headers,
        )
    ).json()

    rewritten = _definition(
        stops=[
            _stop("Симферополь", arrival=None, departure="12:00:00", dropoff=False),
            _stop("Алушта", arrival="13:00:00", departure="13:10:00"),
            _stop("Ялта", arrival="14:00:00", departure=None, pickup=False),
        ],
    )
    rewritten["prices"] = _prices(rewritten["stops"], amount="999.00")
    updated = await client.put(
        f"/api/v1/admin/routes/{route['route_id']}",
        json={"definition": rewritten},
        headers=admin_headers,
    )
    assert updated.status_code == 200

    unchanged = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert unchanged.status_code == 200
    assert unchanged.json()["price"] == trip["price"]
    assert unchanged.json()["departure_at"] == trip["departure_at"]


async def test_a_route_that_produced_trips_cannot_be_deleted(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """Deleting would null the trips' `route_id`, losing the answer to «which schedule made this»."""
    route = await _create_route(client, admin_headers)
    await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1)},
        headers=admin_headers,
    )

    deleted = await client.delete(f"/api/v1/admin/routes/{route['route_id']}", headers=admin_headers)

    assert deleted.status_code == 409
    assert deleted.json()["error"]["code"] == "ROUTE_HAS_TRIPS"
    assert (
        await client.get(f"/api/v1/admin/routes/{route['route_id']}", headers=admin_headers)
    ).status_code == 200


async def test_a_route_that_produced_nothing_is_deleted_outright(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A route entered by mistake needs no archiving: there is nothing in it worth keeping."""
    route = await _create_route(client, admin_headers)

    deleted = await client.delete(f"/api/v1/admin/routes/{route['route_id']}", headers=admin_headers)

    assert deleted.status_code == 204
    assert (
        await client.get(f"/api/v1/admin/routes/{route['route_id']}", headers=admin_headers)
    ).status_code == 404


async def test_route_endpoints_must_serve_their_own_ends(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A run nobody may board at its first stop sells nothing and vanishes from the feed."""
    no_boarding = _definition(
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", pickup=False, dropoff=False),
            _stop("Алушта", arrival="09:00:00", departure="09:10:00"),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
        ],
    )
    response = await client.post(
        "/api/v1/admin/routes", json={"definition": no_boarding}, headers=admin_headers
    )
    assert response.status_code == 422

    no_alighting = _definition(
        name="Без высадки",
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Алушта", arrival="09:00:00", departure="09:10:00"),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False, dropoff=False),
        ],
    )
    assert (
        await client.post("/api/v1/admin/routes", json={"definition": no_alighting}, headers=admin_headers)
    ).status_code == 422


async def test_a_technical_stop_survives_in_the_middle(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A technical stop travels into the trip as it is: the rule only pins the ends."""
    definition = _definition(
        name="С технической остановкой",
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Перевальное", arrival="08:40:00", departure="08:50:00", pickup=False, dropoff=False),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
        ],
    )
    route = await _create_route(client, admin_headers, definition)

    middle = route["stops"][1]
    assert (middle["pickup_allowed"], middle["dropoff_allowed"]) == (False, False)


async def test_promoted_endpoint_takes_over_the_endpoint_role(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A stop promoted to first takes on the origin's role and gives up the middle's."""
    route = await _create_route(client, admin_headers)

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE, "skip": 0},
        headers=admin_headers,
    )

    assert draft.status_code == 200
    stops = draft.json()["stops"]
    assert [stop["name"] for stop in stops] == ["Алушта", "Ялта"]
    assert (stops[0]["pickup_allowed"], stops[0]["dropoff_allowed"]) == (True, False)
    assert (stops[-1]["pickup_allowed"], stops[-1]["dropoff_allowed"]) == (False, True)


async def test_a_restricted_middle_prices_only_what_it_sells_and_still_generates_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """Pickup-only in the middle: no fare leads to it, neither in the route nor in the generated trip."""
    stops = [
        _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
        _stop("Алушта", arrival="09:00:00", departure="09:10:00", dropoff=False),
        _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
    ]
    route = await _create_route(client, admin_headers, _definition(name="С подсадкой", stops=stops))

    assert {(price["from_position"], price["to_position"]) for price in route["prices"]} == {(0, 2), (1, 2)}

    generated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1)},
        headers=admin_headers,
    )

    assert generated.status_code == 200
    [created] = generated.json()["created"]
    trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
    assert {(price["from_position"], price["to_position"]) for price in trip["prices"]} == {(0, 2), (1, 2)}


async def test_route_refuses_a_fare_its_stops_cannot_sell(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    definition = _definition(
        name="С лишней ценой",
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Алушта", arrival="09:00:00", departure="09:10:00", dropoff=False),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
        ],
    )
    definition["prices"] = [*definition["prices"], {"from_position": 0, "to_position": 1, "amount": "100.00"}]

    response = await client.post(
        "/api/v1/admin/routes", json={"definition": definition}, headers=admin_headers
    )

    assert response.status_code == 422
    assert "лишних: 1" in response.json()["error"]["message"]


async def test_promoting_a_stop_the_route_never_boards_is_refused(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A run cannot start at a dropoff-only stop: the route has no fares from it, and cannot have.

    This used to pass only because the matrix had to be filled completely — so the
    dispatcher typed a fare from a stop their own rule said nobody boards at. That fare no
    longer exists, and no trip is quietly generated on an invented one.
    """
    definition = _definition(
        name="С высадочной серединой",
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Алушта", arrival="09:00:00", departure="09:10:00", pickup=False),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
        ],
    )
    route = await _create_route(client, admin_headers, definition)
    assert len(route["prices"]) == 2, "the route holds no fare starting from the middle stop"

    draft = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/draft",
        params={"date": FUTURE_DATE, "skip": 0},
        headers=admin_headers,
    )

    assert draft.status_code == 422
    assert draft.json()["error"]["code"] == "TRIP_VALIDATION"
    assert "Алушта" in draft.json()["error"]["message"]


async def test_route_stops_reuse_the_dictionary(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    await _create_route(client, admin_headers)

    cities = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)

    assert cities.status_code == 200
    names = {item["name"] for item in cities.json()["items"]}
    assert {"Симферополь", "Алушта", "Ялта"} <= names


async def test_routes_require_dispatcher(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/routes")).status_code == 401
    assert (await client.post("/api/v1/admin/routes", json={"definition": _definition()})).status_code == 401
    generation = await client.post(f"/api/v1/admin/routes/{uuid4()}/trips", json={"dates": [FUTURE_DATE]})
    assert generation.status_code == 401


async def test_generation_creates_one_trip_per_date(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    route = await _create_route(client, admin_headers)
    dates = _future_dates(3)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": dates},
        headers=admin_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert result["skipped"] == []
    assert [item["travel_date"] for item in result["created"]] == dates

    listing = await client.get(
        "/api/v1/admin/trips",
        params={"route_id": route["route_id"]},
        headers=admin_headers,
    )
    assert listing.json()["total"] == len(dates)
    assert {item["route_name"] for item in listing.json()["items"]} == {route["name"]}


async def test_generation_skips_dates_that_already_have_a_trip(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    dates = _future_dates(2)
    await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": dates[:1]},
        headers=admin_headers,
    )

    repeated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": dates},
        headers=admin_headers,
    )

    assert repeated.status_code == 200
    result = repeated.json()
    assert [item["travel_date"] for item in result["created"]] == dates[1:]
    assert [(item["travel_date"], item["reason"]) for item in result["skipped"]] == [
        (dates[0], "already_exists")
    ]


async def test_two_generations_at_once_still_make_one_trip_per_date(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """The «already exists» check reads once and then writes for a while; that gap is the bug.

    A dispatcher pressing «Сгенерировать» in two tabs, or twice after losing the first reply,
    used to get two trips on every date of the month: the occupied dates are read before the
    loop, and nothing stopped a second request from reading them before the first had written
    anything. There is no unique index to fall back on — a trip's date is `min(departure_at)`
    over its stops, not a column.

    Each batch is handed to its own stand-in bus and driver, which is what a route lock has to
    cover and nothing else does: two batches sharing a bus are already kept apart by the
    occupancy lock, so a route with one bus would pass this test without a route lock at all.
    """
    route = await _create_route(client, admin_headers)
    dates = _future_dates(3)

    async def generate() -> Response:
        vehicle_id, driver_id = await stand_in()
        return await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates, "vehicle_id": vehicle_id, "driver_id": driver_id},
            headers=admin_headers,
        )

    first, second = await asyncio.gather(generate(), generate())

    assert {first.status_code, second.status_code} == {200}
    created = [item["travel_date"] for response in (first, second) for item in response.json()["created"]]
    assert sorted(created) == dates, "each date belongs to exactly one of the two runs"

    listing = await client.get("/api/v1/admin/trips", params={"limit": 100}, headers=admin_headers)
    assert len(listing.json()["items"]) == len(dates)


async def test_generation_skips_past_dates_but_keeps_the_batch(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    past = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    future = _future_dates(1)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": [past, *future]},
        headers=admin_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert [item["travel_date"] for item in result["created"]] == future
    assert [(item["travel_date"], item["reason"]) for item in result["skipped"]] == [(past, "in_past")]


async def test_generation_applies_skipped_stops_and_seat_override(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1), "skipped_positions": [1], "total_seats": 7},
        headers=admin_headers,
    )

    assert response.status_code == 200
    [created] = response.json()["created"]
    trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
    assert [stop["name"] for stop in trip["stops"]] == ["Симферополь", "Ялта"]
    assert trip["total_seats"] == 7
    assert trip["route_id"] == route["route_id"]
    assert trip["route_name"] == route["name"]


async def test_generation_collapses_repeated_dates(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    route = await _create_route(client, admin_headers)
    [single] = _future_dates(1)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": [single, single, single]},
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert len(response.json()["created"]) == 1
    assert response.json()["skipped"] == []


async def test_occupied_dates_are_listed_for_the_calendar(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    dates = _future_dates(2)
    await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": dates},
        headers=admin_headers,
    )

    response = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/trips/dates",
        params={"from": dates[0], "to": dates[-1]},
        headers=admin_headers,
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["travel_date"] for item in items] == dates
    assert {item["status"] for item in items} == {"scheduled"}


async def test_cancelled_date_stays_visible_but_frees_the_slot(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    dates = _future_dates(1)
    [created] = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates},
            headers=admin_headers,
        )
    ).json()["created"]
    cancelled = await client.post(f"/api/v1/admin/trips/{created['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200

    listed = await client.get(
        f"/api/v1/admin/routes/{route['route_id']}/trips/dates",
        params={"from": dates[0], "to": dates[0]},
        headers=admin_headers,
    )
    assert [item["status"] for item in listed.json()["items"]] == ["cancelled"]

    regenerated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": dates},
        headers=admin_headers,
    )
    assert len(regenerated.json()["created"]) == 1


async def test_generation_rejects_an_oversized_batch(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    route = await _create_route(client, admin_headers)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(181)},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_duplicate_copies_a_route_under_a_new_name(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    route = await _create_route(client, admin_headers)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/duplicate",
        json={"name": "Симферополь → Ялта, вечерний"},
        headers=admin_headers,
    )

    assert response.status_code == 200
    copy = response.json()
    assert copy["route_id"] != route["route_id"]
    assert copy["name"] == "Симферополь → Ялта, вечерний"
    assert [stop["name"] for stop in copy["stops"]] == [stop["name"] for stop in route["stops"]]
    assert [stop["departure_time"] for stop in copy["stops"]] == [
        stop["departure_time"] for stop in route["stops"]
    ]


async def test_reverse_walks_the_stops_back_and_mirrors_the_fares(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The return leg is the same matrix inside out: nobody re-types 28 fares."""
    definition = _definition(
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Алушта", arrival="09:00:00", departure="09:10:00"),
            _stop("Ялта", arrival="10:00:00", departure=None, pickup=False),
        ],
    )
    definition["prices"] = [
        {"from_position": 0, "to_position": 1, "amount": "300.00"},
        {"from_position": 0, "to_position": 2, "amount": "500.00"},
        {"from_position": 1, "to_position": 2, "amount": "250.00"},
    ]
    route = await _create_route(client, admin_headers, definition)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/duplicate",
        json={"name": "Ялта → Симферополь", "reverse": True},
        headers=admin_headers,
    )

    assert response.status_code == 200
    copy = response.json()
    assert [stop["name"] for stop in copy["stops"]] == ["Ялта", "Алушта", "Симферополь"]

    fares = {(price["from_position"], price["to_position"]): price["amount"] for price in copy["prices"]}
    assert fares[(0, 2)] == "500.00", "the way back costs what the way there cost"
    assert fares[(0, 1)] == "250.00", "each mirrored pair inherits its own fare"
    assert fares[(1, 2)] == "300.00", "and so does the pair next to it"


async def test_reversed_endpoints_take_over_their_new_roles(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The terminus becomes the origin, so boarding has to open there."""
    route = await _create_route(client, admin_headers)

    copy = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/duplicate",
            json={"name": "Обратный", "reverse": True},
            headers=admin_headers,
        )
    ).json()

    first, last = copy["stops"][0], copy["stops"][-1]
    assert (first["pickup_allowed"], first["dropoff_allowed"]) == (True, False)
    assert (last["pickup_allowed"], last["dropoff_allowed"]) == (False, True)
    assert first["arrival_time"] is None
    assert last["departure_time"] is None
    assert first["day_offset"] == 0


async def test_reversing_mirrors_what_each_intermediate_stop_is_for(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """Where the outbound run only drops off, the return one only picks up: same stop, city now being left."""
    definition = _definition(
        stops=[
            _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
            _stop("Симферополь", stop="Ашан", arrival="08:15:00", departure="08:20:00", dropoff=False),
            _stop("Ялта", stop="Автовокзал", arrival="10:00:00", departure="10:10:00", pickup=False),
            _stop("Ялта", arrival="10:30:00", departure=None, pickup=False),
        ],
    )
    route = await _create_route(client, admin_headers, definition)

    copy = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/duplicate",
            json={"name": "Ялта → Симферополь", "reverse": True},
            headers=admin_headers,
        )
    ).json()

    roles = [(stop["pickup_allowed"], stop["dropoff_allowed"]) for stop in copy["stops"]]
    assert roles[1] == (True, False), "the second point of the departure city has to board"
    assert roles[2] == (False, True), "the last but one point of the destination city has to let people off"


async def test_reversing_preserves_how_long_the_journey_takes(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The return leg takes as long and waits as long at each stop; only the order changes."""
    definition = _definition(
        name="Ночной",
        stops=[
            _stop("Симферополь", arrival=None, departure="23:40:00", dropoff=False),
            _stop("Алушта", arrival="02:00:00", departure="02:10:00", day_offset=1),
            _stop("Ялта", arrival="06:10:00", departure=None, day_offset=1, pickup=False),
        ],
    )
    route = await _create_route(client, admin_headers, definition)

    copy = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/duplicate",
            json={"name": "Ночной обратный", "reverse": True},
            headers=admin_headers,
        )
    ).json()

    stops = copy["stops"]
    assert [stop["name"] for stop in stops] == ["Ялта", "Алушта", "Симферополь"]
    # Leaves at the same hour the outbound run does, and crosses midnight the same way.
    assert stops[0]["departure_time"] == "23:40:00"
    assert stops[0]["day_offset"] == 0
    assert [stop["day_offset"] for stop in stops] == [0, 1, 1]
    # Outbound: 2h20 + a 10-minute wait + 4h00 = 6h30. Return: 4h00 + 10 + 2h20 — the same.
    assert _minutes(stops[1]["arrival_time"], stops[1]["day_offset"]) - _minutes("23:40:00", 0) == 4 * 60
    assert (
        _minutes(stops[1]["departure_time"], stops[1]["day_offset"])
        - _minutes(
            stops[1]["arrival_time"],
            stops[1]["day_offset"],
        )
        == 10
    )
    assert _minutes(stops[2]["arrival_time"], stops[2]["day_offset"]) - _minutes("23:40:00", 0) == 6 * 60 + 30


async def test_duplicate_refuses_a_name_already_taken(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    route = await _create_route(client, admin_headers)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/duplicate",
        json={"name": route["name"]},
        headers=admin_headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ROUTE_NAME_TAKEN"


async def test_resync_pushes_a_route_edit_into_its_future_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A dispatcher edits the template expecting the runs to follow, and here they safely can."""
    route = await _create_route(client, admin_headers)
    dates = _future_dates(2)
    created = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates},
            headers=admin_headers,
        )
    ).json()["created"]

    rewritten = _definition(
        stops=[
            _stop("Симферополь", arrival=None, departure="12:00:00", dropoff=False),
            _stop("Алушта", arrival="13:00:00", departure="13:10:00"),
            _stop("Ялта", arrival="14:00:00", departure=None, pickup=False),
        ],
    )
    rewritten["prices"] = _prices(rewritten["stops"], amount="999.00")
    assert (
        await client.put(
            f"/api/v1/admin/routes/{route['route_id']}",
            json={"definition": rewritten},
            headers=admin_headers,
        )
    ).status_code == 200

    plan = await client.get(f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers)
    assert plan.status_code == 200
    assert [item["travel_date"] for item in plan.json()["updatable"]] == dates
    assert plan.json()["skipped"] == []

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )
    assert applied.status_code == 200
    assert len(applied.json()["updated"]) == 2

    trip = (await client.get(f"/api/v1/admin/trips/{created[0]['trip_id']}", headers=admin_headers)).json()
    assert trip["price"] == "999.00"
    assert trip["departure_at"].endswith("09:00:00Z"), "noon local is 09:00 UTC"
    assert trip["stops"][0]["name"] == "Симферополь"


async def test_resync_keeps_the_assignment_when_the_route_no_longer_names_one(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """An empty template does not empty the trip: a run always has a bus and a person.

    A route is a schedule and may name neither. A trip already made from it is driven by a
    particular bus and a particular human, so re-applying the template corrects stops and
    fares rather than taking the assignment away.
    """
    route = await _create_route(client, admin_headers)
    created = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": _future_dates(1)},
            headers=admin_headers,
        )
    ).json()["created"]
    before = (await client.get(f"/api/v1/admin/trips/{created[0]['trip_id']}", headers=admin_headers)).json()

    emptied = _definition()
    emptied["prices"] = _prices(emptied["stops"], amount="777.00")
    emptied["vehicle_id"] = None
    emptied["driver_id"] = None
    assert (
        await client.put(
            f"/api/v1/admin/routes/{route['route_id']}",
            json={"definition": emptied},
            headers=admin_headers,
        )
    ).status_code == 200

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )

    assert applied.status_code == 200
    after = (await client.get(f"/api/v1/admin/trips/{created[0]['trip_id']}", headers=admin_headers)).json()
    assert after["price"] == "777.00", "the template rewrote everything else"
    assert after["vehicle"]["vehicle_id"] == before["vehicle"]["vehicle_id"]
    assert after["driver"]["driver_id"] == before["driver"]["driver_id"]


async def test_a_batch_refuses_to_run_without_a_driver(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A batch with no driver is a set of runs the passenger has nowhere to call."""
    route = await _create_route(client, admin_headers)

    refused = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(3), "driver_id": None},
        headers=admin_headers,
    )

    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == "выберите водителя для этой партии рейсов"


async def test_resync_leaves_a_booked_trip_alone(
    client: AsyncClient,
    admin_headers: dict[str, str],
    book: BookFactory,
) -> None:
    """A sold booking is untouchable: the trip keeps its terms and is named in the report."""
    route = await _create_route(client, admin_headers)
    [created] = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": _future_dates(1)},
            headers=admin_headers,
        )
    ).json()["created"]
    assert (await book(created["trip_id"])).status_code == 200

    rewritten = _definition()
    rewritten["prices"] = _prices(rewritten["stops"], amount="999.00")
    await client.put(
        f"/api/v1/admin/routes/{route['route_id']}",
        json={"definition": rewritten},
        headers=admin_headers,
    )

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )

    assert applied.json()["updated"] == []
    [skipped] = applied.json()["skipped"]
    assert skipped["trip_id"] == created["trip_id"]
    assert skipped["reason"] == "has_bookings"

    untouched = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
    assert untouched["price"] == "100.00"


async def test_resync_keeps_the_stops_a_run_was_generated_without(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A skipped stop was a decision about that day rather than about the template, so it stays out."""
    route = await _create_route(client, admin_headers)
    [created] = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": _future_dates(1), "skipped_positions": [1]},
            headers=admin_headers,
        )
    ).json()["created"]

    rewritten = _definition()
    rewritten["prices"] = _prices(rewritten["stops"], amount="777.00")
    await client.put(
        f"/api/v1/admin/routes/{route['route_id']}",
        json={"definition": rewritten},
        headers=admin_headers,
    )

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )

    assert len(applied.json()["updated"]) == 1
    trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
    assert [stop["name"] for stop in trip["stops"]] == ["Симферополь", "Ялта"]
    assert trip["price"] == "777.00"


async def test_resync_leaves_a_hand_edited_trip_alone(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A trip whose stops were edited by hand no longer belongs to the template."""
    route = await _create_route(client, admin_headers)
    [created] = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": _future_dates(1)},
            headers=admin_headers,
        )
    ).json()["created"]
    trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()

    definition = {
        "stops": [
            {
                "name": stop["name"],
                "city": "Гурзуф" if stop["position"] == 1 else stop["city"],
                "stop": "Гурзуф" if stop["position"] == 1 else stop["stop"],
                "arrival_at": stop["arrival_at"],
                "departure_at": stop["departure_at"],
                "pickup_allowed": stop["pickup_allowed"],
                "dropoff_allowed": stop["dropoff_allowed"],
            }
            for stop in trip["stops"]
        ],
        "prices": [
            {"from_position": p["from_position"], "to_position": p["to_position"], "amount": p["amount"]}
            for p in trip["prices"]
        ],
        "total_seats": trip["total_seats"],
        "vehicle_id": trip["vehicle"]["vehicle_id"],
        "driver_id": trip["driver"]["driver_id"],
    }
    edited = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        json={"expected_version": trip["version"], "definition": definition},
        headers=admin_headers,
    )
    assert edited.status_code == 200

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )

    assert applied.json()["updated"] == []
    assert [item["reason"] for item in applied.json()["skipped"]] == ["customised"]


async def test_resync_ignores_trips_that_already_left(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    route = await _create_route(client, admin_headers)
    await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1)},
        headers=admin_headers,
    )

    plan = (
        await client.get(f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers)
    ).json()
    assert len(plan["updatable"]) == 1

    [item] = plan["updatable"]
    cancelled = await client.post(f"/api/v1/admin/trips/{item['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200

    after = (
        await client.get(f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers)
    ).json()
    assert after["updatable"] == []
    assert after["skipped"] == []


async def test_archived_route_leaves_the_list_but_keeps_its_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A seasonal route is retired rather than deleted: the link its trips carry has to survive."""
    route = await _create_route(client, admin_headers)
    [created] = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": _future_dates(1)},
            headers=admin_headers,
        )
    ).json()["created"]

    archived = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )
    assert archived.status_code == 200
    assert archived.json()["is_archived"] is True

    assert (await client.get("/api/v1/admin/routes", headers=admin_headers)).json()["items"] == []
    with_archived = await client.get(
        "/api/v1/admin/routes",
        params={"include_archived": "true"},
        headers=admin_headers,
    )
    assert [item["route_id"] for item in with_archived.json()["items"]] == [route["route_id"]]

    trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
    assert trip["route_id"] == route["route_id"], "archiving keeps the link that deleting would cut"

    restored = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/archive",
        json={"archived": False},
        headers=admin_headers,
    )
    assert restored.json()["is_archived"] is False


async def test_route_edits_are_audited(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """«Who moved the departure, and when» must be answerable here as it is for trips."""
    route = await _create_route(client, admin_headers)
    rewritten = _definition()
    rewritten["prices"] = _prices(rewritten["stops"], amount="555.00")
    await client.put(
        f"/api/v1/admin/routes/{route['route_id']}",
        json={"definition": rewritten},
        headers=admin_headers,
    )
    await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    log = await client.get("/api/v1/admin/audit", params={"limit": 50}, headers=admin_headers)

    assert log.status_code == 200
    entries = [item for item in log.json()["items"] if item["target_type"] == "route"]
    assert [item["action"] for item in entries] == ["route_archived", "route_updated", "route_created"]
    updated = next(item for item in entries if item["action"] == "route_updated")
    assert updated["before"]["prices"][0]["amount"] == "100.00"
    assert updated["after"]["prices"][0]["amount"] == "555.00"


async def test_the_routes_vehicle_reaches_every_trip_it_generates(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A vehicle on a route exists so nobody picks the same bus thirty times for a month of runs."""
    vehicle = (
        await client.post(
            "/api/v1/admin/vehicles",
            json={
                "definition": {
                    "name": "Mercedes-Benz Viano",
                    "description": "",
                    "plate": "х333хх82",
                    "seats": 8,
                    "photos": [],
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )
    ).json()
    route = await _create_route(
        client,
        admin_headers,
        {**_definition(), "vehicle_id": vehicle["vehicle_id"]},
    )
    assert route["vehicle"]["plate"] == "х333хх82"

    generated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(3)},
        headers=admin_headers,
    )

    assert generated.status_code == 200
    for created in generated.json()["created"]:
        trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
        assert trip["vehicle"]["vehicle_id"] == vehicle["vehicle_id"]

    listing = await client.get("/api/v1/admin/routes", headers=admin_headers)
    assert listing.json()["items"][0]["vehicle_name"] == "Mercedes-Benz Viano"


async def test_generating_from_a_route_whose_bus_was_retired_fails_once_not_per_date(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """Sixty identical «skipped» lines are noise rather than a report: one sentence is worth more."""
    vehicle = (
        await client.post(
            "/api/v1/admin/vehicles",
            json={
                "definition": {
                    "name": "Mercedes-Benz Sprinter",
                    "description": "",
                    "plate": "а001аа82",
                    "seats": 19,
                    "photos": [],
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )
    ).json()
    route = await _create_route(
        client,
        admin_headers,
        {**_definition(name="Сезонный"), "vehicle_id": vehicle["vehicle_id"]},
    )
    await client.post(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    refused = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(5)},
        headers=admin_headers,
    )

    assert refused.status_code == 422
    assert "списано" in refused.json()["error"]["message"]


async def test_a_batch_refuses_to_run_without_a_vehicle(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """An empty value in the dialog means «no vehicle» — and a trip without one is not created.

    The refusal arrives once for the whole batch rather than as thirty identical skips: it
    is the settings that are wrong, not any particular date.
    """
    vehicle = (
        await client.post(
            "/api/v1/admin/vehicles",
            json={
                "definition": {
                    "name": "Ford Transit",
                    "description": "",
                    "plate": "в002вв82",
                    "seats": 16,
                    "photos": [],
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )
    ).json()
    route = await _create_route(
        client,
        admin_headers,
        {**_definition(name="С машиной"), "vehicle_id": vehicle["vehicle_id"]},
    )

    inherited = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1, start_in_days=40)},
        headers=admin_headers,
    )
    refused = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1, start_in_days=41), "vehicle_id": None},
        headers=admin_headers,
    )

    first = (
        await client.get(
            f"/api/v1/admin/trips/{inherited.json()['created'][0]['trip_id']}",
            headers=admin_headers,
        )
    ).json()

    assert first["vehicle"]["vehicle_id"] == vehicle["vehicle_id"]
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == "выберите транспортное средство для этой партии рейсов"


async def test_renaming_keeps_the_comparison_key_in_step_with_the_name(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The comparison key is stored next to the name, so a rename has to rewrite it too.

    Were the two to drift apart, the route would stop being findable by search and lose its
    protection against a duplicate — silently. That is the one risk of keeping a key beside
    a name, and this is where it is checked.
    """
    route = await _create_route(client, admin_headers, _definition(name="Утренний"))

    renamed = await client.put(
        f"/api/v1/admin/routes/{route['route_id']}",
        json={"definition": _definition(name="Щёлкино → Ялта")},
        headers=admin_headers,
    )
    assert renamed.status_code == 200

    found = await client.get("/api/v1/admin/routes", params={"query": "щелкино"}, headers=admin_headers)
    assert [item["name"] for item in found.json()["items"]] == ["Щёлкино → Ялта"]

    gone = await client.get("/api/v1/admin/routes", params={"query": "утренний"}, headers=admin_headers)
    assert gone.json()["items"] == []

    taken = await client.post(
        "/api/v1/admin/routes",
        json={"definition": _definition(name="щелкино → ялта")},
        headers=admin_headers,
    )
    assert taken.status_code == 409


async def test_the_routes_driver_reaches_every_trip_it_generates(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A driver on a route is the same default a vehicle is: a month of runs, one choice."""
    driver = (
        await client.post(
            "/api/v1/admin/drivers",
            json={
                "definition": {
                    "last_name": "Иванов",
                    "first_name": "Иван",
                    "middle_name": "Иванович",
                    "phone": "+79991234567",
                    "photo": None,
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )
    ).json()
    route = await _create_route(
        client,
        admin_headers,
        {**_definition(name="С водителем"), "driver_id": driver["driver_id"]},
    )
    assert route["driver"]["full_name"] == "Иванов Иван Иванович"

    generated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(3, start_in_days=61)},
        headers=admin_headers,
    )

    assert generated.status_code == 200
    assert len(generated.json()["created"]) == 3
    for created in generated.json()["created"]:
        trip = (await client.get(f"/api/v1/admin/trips/{created['trip_id']}", headers=admin_headers)).json()
        assert trip["driver"]["driver_id"] == driver["driver_id"]

    listing = await client.get("/api/v1/admin/routes", headers=admin_headers)
    assert listing.json()["items"][0]["driver_name"] == "Иванов Иван Иванович"


async def test_a_batch_can_be_handed_to_a_stand_in_driver(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A stand-in drives one batch of dates while the schedule keeps its regular driver."""

    async def _make_driver(last_name: str, phone: str) -> dict:
        response = await client.post(
            "/api/v1/admin/drivers",
            json={
                "definition": {
                    "last_name": last_name,
                    "first_name": "Иван",
                    "middle_name": "Иванович",
                    "phone": phone,
                    "photo": None,
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )
        response.raise_for_status()
        return response.json()

    regular = await _make_driver("Иванов", "+79991234567")
    stand_in = await _make_driver("Петров", "+79995556677")
    route = await _create_route(
        client,
        admin_headers,
        {**_definition(name="С подменой"), "driver_id": regular["driver_id"]},
    )

    inherited = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1, start_in_days=71)},
        headers=admin_headers,
    )
    overridden = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": _future_dates(1, start_in_days=81), "driver_id": stand_in["driver_id"]},
        headers=admin_headers,
    )

    first = (
        await client.get(
            f"/api/v1/admin/trips/{inherited.json()['created'][0]['trip_id']}",
            headers=admin_headers,
        )
    ).json()
    second = (
        await client.get(
            f"/api/v1/admin/trips/{overridden.json()['created'][0]['trip_id']}",
            headers=admin_headers,
        )
    ).json()

    assert first["driver"]["driver_id"] == regular["driver_id"]
    assert second["driver"]["driver_id"] == stand_in["driver_id"]


_NIGHT_ROUTE = [
    _stop("Симферополь", arrival=None, departure="23:40:00", dropoff=False),
    _stop("Джанкой", arrival="00:50:00", departure="01:00:00", day_offset=1),
    _stop("Мелитополь", arrival="05:00:00", departure=None, day_offset=1, pickup=False),
]


async def test_a_night_route_generated_without_its_first_stop_stays_on_the_asked_date(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """One name, `travel_date`, has to mean the same thing when written and when read back.

    Generation lays every stop on `travel_date + day_offset`, counting from the route's own
    first stop. Reading it back takes the local date of the first stop the run actually
    serves. While position 0 is served the two agree, because its offset is zero by
    construction — but skip it on a route that crosses midnight and they are a day apart.
    Nothing announces that: the trip is created on the wrong day, every resync moves it one
    day further, and generation never sees the asked date as taken, so it offers to create
    the same run again.
    """
    route = await _create_route(client, admin_headers, _definition(stops=_NIGHT_ROUTE))
    [asked] = _future_dates(1)

    generated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": [asked], "skipped_positions": [0]},
        headers=admin_headers,
    )

    assert generated.status_code == 200
    [created] = generated.json()["created"]
    assert created["travel_date"] == asked
    departure = await _first_departure(client, admin_headers, created["trip_id"])
    assert departure == asked, "the run departs on the date it was asked for"

    resynced = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync",
        headers=admin_headers,
    )
    assert resynced.status_code == 200
    assert await _first_departure(client, admin_headers, created["trip_id"]) == asked, (
        "and re-applying the template leaves it there"
    )

    repeated = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips",
        json={"dates": [asked], "skipped_positions": [0]},
        headers=admin_headers,
    )
    assert [item["reason"] for item in repeated.json()["skipped"]] == ["already_exists"], (
        "and the date is seen as taken, so the same run is not offered twice"
    )
    assert repeated.json()["created"] == []


async def _first_departure(client: AsyncClient, headers: dict[str, str], trip_id: str) -> str:
    """Return the local date the trip's first served stop departs on."""
    trip = await client.get(f"/api/v1/admin/trips/{trip_id}", headers=headers)
    trip.raise_for_status()
    departure_at = datetime.fromisoformat(trip.json()["stops"][0]["departure_at"])
    return departure_at.astimezone(LOCAL_TIME_ZONE).date().isoformat()


async def test_a_copy_named_with_spaces_is_refused_rather_than_fatal(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """`min_length` counts characters, and a space is one — the rule has to say so itself.

    The copy's content is assembled in the service rather than by FastAPI, so a rule broken
    there arrives as a pydantic error nothing is registered for and leaves as a 500: the
    dispatcher is told the server broke rather than what to type. The name is the only part
    of a copy they supply, so it is checked where they supply it, under the same rule the
    route itself is named by.
    """
    route = await _create_route(client, admin_headers)

    response = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/duplicate",
        json={"name": "   ", "reverse": False},
        headers=admin_headers,
    )

    assert response.status_code == 422
    assert "название маршрута не может быть пустым" in response.json()["error"]["message"]


_FOUR_STOPS = [
    _stop("Симферополь", arrival=None, departure="08:00:00", dropoff=False),
    _stop("Алушта", arrival="09:00:00", departure="09:10:00"),
    _stop("Гурзуф", arrival="09:40:00", departure="09:50:00"),
    _stop("Ялта", arrival="10:30:00", departure=None, pickup=False),
]


async def test_one_run_the_template_no_longer_fits_does_not_take_the_batch_with_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A resync reports what it could not do, the way generation does — it does not abort.

    Runs made from one route can serve different subsets of it, and an edit that is fine for
    one subset can leave another with a pair the template no longer prices. That refusal used
    to escape the use case: the dispatcher saw «ресинк не прошёл», got no report of what was
    skipped, and the runs rewritten before the bad one stayed rewritten and committed —
    written first, refused after, which is the one order this application cannot undo.
    """
    route = await _create_route(client, admin_headers, _definition(stops=_FOUR_STOPS))
    dates = _future_dates(2)
    whole = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates[:1]},
            headers=admin_headers,
        )
    ).json()["created"]
    short = (
        await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates[1:], "skipped_positions": [2, 3]},
            headers=admin_headers,
        )
    ).json()["created"]

    # The middle city stops letting passengers off, so the pair ending there leaves the matrix —
    # and that pair is the entire short run.
    narrowed = [*_FOUR_STOPS]
    narrowed[1] = _stop("Алушта", arrival="09:00:00", departure="09:10:00", dropoff=False)
    edited = _definition(stops=narrowed)
    edited["prices"] = _prices(narrowed, amount="150.00")
    assert (
        await client.put(
            f"/api/v1/admin/routes/{route['route_id']}",
            json={"definition": edited},
            headers=admin_headers,
        )
    ).status_code == 200

    applied = await client.post(
        f"/api/v1/admin/routes/{route['route_id']}/trips/resync", headers=admin_headers
    )

    assert applied.status_code == 200, "the batch reports, it does not fail"
    result = applied.json()
    assert [item["trip_id"] for item in result["updated"]] == [whole[0]["trip_id"]]
    [refused] = [item for item in result["skipped"] if item["trip_id"] == short[0]["trip_id"]]
    assert refused["reason"] == "invalid"
    assert "Алушта" in refused["message"], "and says which stop stands in the way"

    rewritten = await client.get(f"/api/v1/admin/trips/{whole[0]['trip_id']}", headers=admin_headers)
    assert rewritten.json()["price"] == "150.00", "the run that did fit really was re-applied"


_ASKS_THE_DICTIONARY = re.compile(r"name_key\s*=")


async def test_a_batch_reads_the_dictionary_once_however_many_runs_it_makes(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The stops of a route do not change between its runs, so neither does the answer.

    Every stop written used to be resolved by name against the dictionary — a city lookup and
    a point lookup each — and a run is written per date. A month over ten stops is six hundred
    identical reads inside one HTTP call, on top of the rest of the work. The names are the
    same for every run of the batch, so the cost has no business growing with it.
    """
    route = await _create_route(client, admin_headers)
    dates = _future_dates(5)

    one_run = await _dictionary_reads(client, admin_headers, route, dates[:1])
    four_runs = await _dictionary_reads(client, admin_headers, route, dates[1:])

    assert one_run > 0, "the dictionary still has to be read"
    assert four_runs == one_run, "and reading it costs the same whether the batch is one date or four"


async def _dictionary_reads(
    client: AsyncClient,
    headers: dict[str, str],
    route: dict,
    dates: list[str],
) -> int:
    """Generate these dates and count the statements that went to the dictionary."""
    with captured_statements() as statements:
        generated = await client.post(
            f"/api/v1/admin/routes/{route['route_id']}/trips",
            json={"dates": dates},
            headers=headers,
        )

    assert len(generated.json()["created"]) == len(dates), generated.json()
    # Filtering on `name_key` is what asking the dictionary a question looks like. Merely
    # selecting the column does not count: loading a trip joins its cities and reads it too.
    return len([statement for statement in statements if _ASKS_THE_DICTIONARY.search(statement)])
