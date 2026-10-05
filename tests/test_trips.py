"""Trip administration and passenger-facing listing."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.application.types.constants import POINT_MAX_LENGTH
from backend.application.types.enums import AdminTripStatusFilter
from backend.infrastructure.database.repositories import TripRepository
from tests.conftest import BookFactory, StandInFactory, TripFactory, captured_statements


def _definition(
    trip: dict,
    *,
    total_seats: int,
    destination: str | None = None,
    full_route_price: str | None = None,
) -> dict:
    renamed = destination is not None
    stops = [
        {
            "name": destination if renamed and index == len(trip["stops"]) - 1 else stop["name"],
            "city": destination if renamed and index == len(trip["stops"]) - 1 else stop["city"],
            "stop": destination if renamed and index == len(trip["stops"]) - 1 else stop["stop"],
            "arrival_at": stop["arrival_at"],
            "departure_at": stop["departure_at"],
            "pickup_allowed": stop["pickup_allowed"],
            "dropoff_allowed": stop["dropoff_allowed"],
        }
        for index, stop in enumerate(trip["stops"])
    ]
    prices = [
        {
            "from_position": price["from_position"],
            "to_position": price["to_position"],
            "amount": (
                full_route_price
                if full_route_price is not None
                and price["from_position"] == 0
                and price["to_position"] == len(trip["stops"]) - 1
                else price["amount"]
            ),
        }
        for price in trip["prices"]
    ]
    return {
        "stops": stops,
        "prices": prices,
        "total_seats": total_seats,
        "vehicle_id": trip["vehicle"]["vehicle_id"],
        "driver_id": trip["driver"]["driver_id"],
    }


async def test_create_appears_in_public_and_admin_listings(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=10)

    assert trip["free_seats"] == 10
    assert trip["booked_seats"] == 0
    assert trip["version"] == 1
    assert trip["status"] == "scheduled"

    public = await client.get("/api/v1/trips")
    assert any(item["trip_id"] == trip["trip_id"] for item in public.json()["items"])

    admin = await client.get("/api/v1/admin/trips", headers=admin_headers)
    assert any(item["trip_id"] == trip["trip_id"] for item in admin.json()["items"])


async def test_stop_suggestions_are_scoped_to_one_city(client: AsyncClient, make_trip: TripFactory) -> None:
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    await make_trip(origin="Симферополь (ЖД вокзал)", destination="Алушта")
    await make_trip(origin="Севастополь (Ашан)", destination="Ялта")

    response = await client.get(
        "/api/v1/trips/stops/suggest",
        params={"city": "Симферополь", "query": "а", "limit": 8},
    )

    assert response.status_code == 200
    assert response.json()["items"] == ["Ашан", "ЖД вокзал"]


async def test_same_stop_name_in_two_cities_stays_separate(
    client: AsyncClient, make_trip: TripFactory
) -> None:
    """The same point name exists in two cities, and those are two different places."""
    simferopol = await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    sevastopol = await make_trip(origin="Севастополь (Ашан)", destination="Ялта")

    assert simferopol["stops"][0]["name"] == "Симферополь (Ашан)"
    assert sevastopol["stops"][0]["name"] == "Севастополь (Ашан)"

    for city, expected in (("Симферополь", "Симферополь (Ашан)"), ("Севастополь", "Севастополь (Ашан)")):
        response = await client.get("/api/v1/trips", params={"origin": city, "destination": "Ялта"})
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["origin"] == expected


async def test_dictionary_reuses_entries_ignoring_case_and_yo(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    first = await make_trip(origin="Щёлкино (Автостанция)", destination="Ялта")
    second = await make_trip(origin="щелкино (автостанция)", destination="Алушта")

    response = await client.get("/api/v1/trips", params={"origin": "Щелкино"})

    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["trip_id"] for item in items} == {first["trip_id"], second["trip_id"]}
    assert all(item["origin"] == "Щёлкино (Автостанция)" for item in items)


async def test_city_suggestions_treat_wildcards_as_literal_text(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    await make_trip(origin="Симферополь", destination="Ялта")

    response = await client.get("/api/v1/trips/cities/suggest", params={"query": "%", "limit": 8})

    assert response.status_code == 200
    assert response.json()["items"] == []


async def test_resaving_a_stop_spelled_differently_is_not_a_stop_change(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """«Щелкино» and «Щёлкино» are one stop, and a price edit must not trip over the difference."""
    trip = await make_trip(origin="Щёлкино (Автостанция)", destination="Ялта", price="100.00")
    assert (await book(trip["trip_id"])).status_code == 200

    definition = _definition(trip, total_seats=trip["total_seats"], full_route_price="150.00")
    definition["stops"][0] |= {"city": "щелкино", "stop": "автостанция", "name": "щелкино - автостанция"}

    response = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        json={"expected_version": trip["version"], "definition": definition},
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert response.json()["price"] == "150.00"
    assert response.json()["stops"][0]["name"] == "Щёлкино (Автостанция)"


async def test_stop_label_is_rebuilt_from_the_dictionary_not_taken_from_input(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """A stop label must never disagree with its city, so the server composes it itself."""
    vehicle_id, driver_id = await stand_in()
    body = {
        "definition": {
            "stops": [
                {
                    "name": "Совершенно другое место",
                    "city": "Симферополь",
                    "stop": "Ашан",
                    "arrival_at": None,
                    "departure_at": "2030-09-01T05:00:00Z",
                    "pickup_allowed": True,
                    "dropoff_allowed": False,
                },
                {
                    "city": "Ялта",
                    "stop": "Ялта",
                    "arrival_at": "2030-09-01T08:00:00Z",
                    "departure_at": None,
                    "pickup_allowed": False,
                    "dropoff_allowed": True,
                },
            ],
            "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
            "total_seats": 5,
            "vehicle_id": vehicle_id,
            "driver_id": driver_id,
        },
    }

    response = await client.post("/api/v1/admin/trips", json=body, headers=admin_headers)

    assert response.status_code == 200
    stops = response.json()["stops"]
    assert [stop["name"] for stop in stops] == ["Симферополь (Ашан)", "Ялта"]
    assert stops[1]["city"] == "Ялта"


async def test_passenger_suggestions_hide_cities_without_trips(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A typo left in the dictionary must not sit in a passenger's menu for years."""
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    typo = await client.post(
        "/api/v1/admin/dictionary/cities",
        json={"name": "Симфрополь"},
        headers=admin_headers,
    )
    assert typo.status_code == 200

    passenger = await client.get("/api/v1/trips/cities/suggest", params={"query": "симф", "limit": 8})
    assert [item["city"] for item in passenger.json()["items"]] == ["Симферополь"]

    dispatcher = await client.get(
        "/api/v1/admin/dictionary/cities/suggest",
        params={"query": "симф", "limit": 8},
        headers=admin_headers,
    )
    assert {item["city"] for item in dispatcher.json()["items"]} == {"Симферополь", "Симфрополь"}


async def test_passenger_suggestions_drop_a_city_once_its_trips_are_gone(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    assert (
        await client.delete(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    ).status_code == 204

    passenger = await client.get("/api/v1/trips/cities/suggest", params={"query": "симф", "limit": 8})
    assert passenger.json()["items"] == []

    dispatcher = await client.get(
        "/api/v1/admin/dictionary/cities/suggest",
        params={"query": "симф", "limit": 8},
        headers=admin_headers,
    )
    assert [item["city"] for item in dispatcher.json()["items"]] == ["Симферополь"]


async def test_dispatcher_stop_suggestions_ignore_whether_trips_exist(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    await client.delete(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)

    passenger = await client.get(
        "/api/v1/trips/stops/suggest",
        params={"city": "Симферополь", "query": "аш"},
    )
    assert passenger.json()["items"] == []

    dispatcher = await client.get(
        "/api/v1/admin/dictionary/stops/suggest",
        params={"city": "Симферополь", "query": "аш"},
        headers=admin_headers,
    )
    assert dispatcher.json()["items"] == ["Ашан"]


async def test_city_suggestions_return_distinct_matches(client: AsyncClient, make_trip: TripFactory) -> None:
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    await make_trip(origin="Симферополь (ЖД вокзал)", destination="Алушта")
    await make_trip(origin="Севастополь", destination="Ялта")

    response = await client.get(
        "/api/v1/trips/cities/suggest",
        params={"query": "симф", "limit": 8},
    )

    assert response.status_code == 200
    assert response.json()["items"] == [{"city": "Симферополь", "stop": None}]


async def test_city_suggestions_match_stop_names(client: AsyncClient, make_trip: TripFactory) -> None:
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    await make_trip(origin="Севастополь", destination="Ялта")

    response = await client.get(
        "/api/v1/trips/cities/suggest",
        params={"query": "аша", "limit": 8},
    )

    assert response.status_code == 200
    assert response.json()["items"] == [{"city": "Симферополь", "stop": "Ашан"}]


async def test_public_search_supports_partial_stop_name(client: AsyncClient, make_trip: TripFactory) -> None:
    trip = await make_trip(origin="Симферополь (Ашан)", destination="Ялта")

    response = await client.get(
        "/api/v1/trips",
        params={"origin": "Симферополь", "destination": "Ялт"},
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["trip_id"] == trip["trip_id"]


async def test_search_by_a_whole_stop_label_finds_the_city_behind_it(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    """A whole stop label pasted from a trip card or a link is a search for the city in it."""
    trip = await make_trip(origin="Симферополь (Ашан)", destination="Ялта")

    response = await client.get(
        "/api/v1/trips",
        params={"origin": "Симферополь (Ашан)", "destination": "Ялта"},
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["trip_id"] for item in items] == [trip["trip_id"]]
    assert items[0]["origin"] == "Симферополь (Ашан)"


async def test_admin_trip_listing_paginates_searches_and_filters_capacity(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    searchable = await make_trip(seats=3, origin="Севастополь", destination="Ялта")
    full = await make_trip(seats=2, origin="Москва", destination="Казань")
    cancelled = await make_trip(seats=4, origin="Псков", destination="Тверь")
    await book(full["trip_id"], seats=2)
    await client.post(f"/api/v1/admin/trips/{cancelled['trip_id']}/cancel", headers=admin_headers)

    page = await client.get("/api/v1/admin/trips", params={"limit": 2}, headers=admin_headers)
    assert page.status_code == 200
    assert page.json()["total"] == 3
    assert len(page.json()["items"]) == 2

    search = await client.get(
        "/api/v1/admin/trips",
        params={"query": "Севастополь"},
        headers=admin_headers,
    )
    assert search.json()["total"] == 1
    assert search.json()["items"][0]["trip_id"] == searchable["trip_id"]

    identifier_search = await client.get(
        "/api/v1/admin/trips",
        params={"query": searchable["trip_id"]},
        headers=admin_headers,
    )
    assert identifier_search.json()["total"] == 1
    assert identifier_search.json()["items"][0]["trip_id"] == searchable["trip_id"]

    full_page = await client.get(
        "/api/v1/admin/trips",
        params={"status": "full"},
        headers=admin_headers,
    )
    assert full_page.json()["total"] == 1
    assert full_page.json()["items"][0]["trip_id"] == full["trip_id"]

    cancelled_page = await client.get(
        "/api/v1/admin/trips",
        params={"status": "cancelled"},
        headers=admin_headers,
    )
    assert cancelled_page.json()["total"] == 1
    assert cancelled_page.json()["items"][0]["trip_id"] == cancelled["trip_id"]


async def test_the_dispatcher_can_ask_for_one_day_of_the_schedule(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """«What have I got on the first of September» is the question the date filter exists for.

    The bounds are half-open: a day is [00:00, next 00:00). A trip leaving exactly at the
    following midnight belongs to the next day, not to both at once.
    """
    wanted = await make_trip(origin="Ялта", departure_at="2030-09-01T10:00:00Z")
    midnight_next = await make_trip(origin="Керчь", departure_at="2030-09-02T00:00:00Z")
    await make_trip(origin="Судак", departure_at="2030-08-31T23:00:00Z")

    day = await client.get(
        "/api/v1/admin/trips",
        params={"departure_from": "2030-09-01T00:00:00Z", "departure_to": "2030-09-02T00:00:00Z"},
        headers=admin_headers,
    )

    assert day.status_code == 200
    assert [item["trip_id"] for item in day.json()["items"]] == [wanted["trip_id"]]

    next_day = await client.get(
        "/api/v1/admin/trips",
        params={"departure_from": "2030-09-02T00:00:00Z", "departure_to": "2030-09-03T00:00:00Z"},
        headers=admin_headers,
    )

    assert [item["trip_id"] for item in next_day.json()["items"]] == [midnight_next["trip_id"]]


async def test_the_dispatcher_can_ask_what_one_bus_and_one_person_are_doing(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    stand_in: StandInFactory,
) -> None:
    """«The bus is in for repairs» and «the driver is ill» are two questions and one list.

    The filters are independent: a bus and a person pair up freely across trips, so given
    together they narrow the answer to the intersection rather than the union. The dates
    differ on purpose — one bus in two places at once is what the occupancy rule refuses.
    """
    vehicle_id, driver_id = await stand_in()
    other_vehicle_id, other_driver_id = await stand_in()
    mine = await make_trip(
        origin="Ялта",
        departure_at="2030-09-01T10:00:00Z",
        vehicle_id=vehicle_id,
        driver_id=driver_id,
    )
    same_bus_other_person = await make_trip(
        origin="Керчь",
        departure_at="2030-09-03T10:00:00Z",
        vehicle_id=vehicle_id,
        driver_id=other_driver_id,
    )
    await make_trip(
        origin="Судак",
        departure_at="2030-09-05T10:00:00Z",
        vehicle_id=other_vehicle_id,
        driver_id=other_driver_id,
    )

    by_vehicle = await client.get(
        "/api/v1/admin/trips",
        params={"vehicle_id": vehicle_id},
        headers=admin_headers,
    )
    assert {item["trip_id"] for item in by_vehicle.json()["items"]} == {
        mine["trip_id"],
        same_bus_other_person["trip_id"],
    }

    by_driver = await client.get(
        "/api/v1/admin/trips", params={"driver_id": driver_id}, headers=admin_headers
    )
    assert [item["trip_id"] for item in by_driver.json()["items"]] == [mine["trip_id"]]
    # The row names whose run it is: filtering by a person without seeing them in the answer
    # would mean trusting your own memory of what you picked.
    assert by_driver.json()["items"][0]["driver"]["full_name"] == "Подменный Водитель №1"

    together = await client.get(
        "/api/v1/admin/trips",
        params={"vehicle_id": vehicle_id, "driver_id": other_driver_id},
        headers=admin_headers,
    )
    assert [item["trip_id"] for item in together.json()["items"]] == [same_bus_other_person["trip_id"]]


async def test_admin_trip_list_is_linear_and_detail_keeps_full_price_matrix(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    departure = datetime(2030, 9, 1, 8, tzinfo=UTC)
    stop_count = 8
    stops = []
    for position in range(stop_count):
        point_time = departure + timedelta(hours=position)
        stops.append(
            {
                "name": f"Точка {position + 1}",
                "arrival_at": point_time.isoformat() if position else None,
                "departure_at": (
                    (point_time + timedelta(minutes=10)).isoformat()
                    if 0 < position < stop_count - 1
                    else point_time.isoformat()
                    if position == 0
                    else None
                ),
                "pickup_allowed": position < stop_count - 1,
                "dropoff_allowed": position > 0,
            },
        )
    trip = await make_trip(stops=stops)

    listing = await client.get(
        "/api/v1/admin/trips",
        params={"query": trip["trip_id"]},
        headers=admin_headers,
    )
    assert listing.status_code == 200
    item = listing.json()["items"][0]
    assert set(item) == {
        "driver",
        "trip_id",
        "origin",
        "destination",
        "departure_at",
        "arrival_at",
        "price",
        "total_seats",
        "booked_seats",
        "free_seats",
        "status",
        "segments",
        "route_id",
        "route_name",
        "vehicle",
    }
    assert len(item["segments"]) == stop_count - 1

    detail = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert detail.status_code == 200
    assert len(detail.json()["stops"]) == stop_count
    assert len(detail.json()["prices"]) == stop_count * (stop_count - 1) // 2


async def test_admin_trip_repository_uses_two_queries_and_materializes_fullness(
    db_engine: AsyncEngine,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=2)
    await book(trip["trip_id"], seats=2)
    with captured_statements() as statements:
        async with AsyncSession(db_engine) as session:
            await TripRepository.list_all_page(
                session,
                now=datetime.now(UTC),
                limit=25,
                offset=0,
                status=AdminTripStatusFilter.FULL,
            )

    assert len(statements) == 2
    assert "MATERIALIZED" in statements[0]
    assert "admin_segment_loads" in statements[0]
    assert "trip_prices" not in statements[1]


async def test_admin_trip_page_past_the_end_still_reports_the_total(
    db_engine: AsyncEngine,
    make_trip: TripFactory,
) -> None:
    """The page is empty, the count is not — otherwise the caller cannot page back to it.

    The total comes from the left side of an outer join, so an over-the-end page arrives as
    one row of nothing but the count. Everything that reads a trip out of a row — the joined
    vehicle and driver among them — must be kept away from that row.
    """
    await make_trip()
    async with AsyncSession(db_engine) as session:
        trips, segments, total = await TripRepository.list_all_page(
            session,
            now=datetime.now(UTC),
            limit=25,
            offset=25,
        )

    assert trips == ()
    assert segments == ()
    assert total == 1


async def test_endpoint_stops_only_expose_applicable_schedule_times(make_trip: TripFactory) -> None:
    trip = await make_trip()

    first, last = trip["stops"]
    assert first["arrival_at"] is None
    assert first["departure_at"] is not None
    assert last["arrival_at"] is not None
    assert last["departure_at"] is None


async def test_create_rejects_schedule_time_on_wrong_endpoint(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    vehicle_id, driver_id = await stand_in()
    response = await client.post(
        "/api/v1/admin/trips",
        headers=admin_headers,
        json={
            "definition": {
                "stops": [
                    {
                        "name": "A",
                        "city": "A",
                        "stop": "A",
                        "arrival_at": "2030-09-01T10:00:00Z",
                        "departure_at": "2030-09-01T10:00:00Z",
                        "pickup_allowed": True,
                        "dropoff_allowed": False,
                    },
                    {
                        "name": "B",
                        "city": "B",
                        "stop": "B",
                        "arrival_at": "2030-09-01T12:00:00Z",
                        "departure_at": None,
                        "pickup_allowed": False,
                        "dropoff_allowed": True,
                    },
                ],
                "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
                "total_seats": 5,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        },
    )

    assert response.status_code == 422
    assert "у первой остановки задаётся только время отправления" in response.json()["error"]["message"]


async def test_public_detail_derives_free_seats(client: AsyncClient, make_trip: TripFactory, book) -> None:
    trip = await make_trip(seats=5)
    await book(trip["trip_id"], seats=2)

    detail = await client.get(f"/api/v1/trips/{trip['trip_id']}")
    assert detail.status_code == 200
    assert detail.json()["free_seats"] == 3


async def test_update_bumps_version_and_rejects_stale(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=10)
    payload = {
        "expected_version": 1,
        "definition": _definition(trip, total_seats=12, destination="Уфа", full_route_price="150.00"),
    }
    ok = await client.put(f"/api/v1/admin/trips/{trip['trip_id']}", json=payload, headers=admin_headers)
    assert ok.status_code == 200
    assert ok.json()["version"] == 2
    assert ok.json()["destination"] == "Уфа"

    stale = await client.put(f"/api/v1/admin/trips/{trip['trip_id']}", json=payload, headers=admin_headers)
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "TRIP_VERSION_CONFLICT"


async def test_a_locked_row_is_re_read_and_not_served_from_the_session(
    db_engine: AsyncEngine,
    make_trip: TripFactory,
) -> None:
    """Taking a lock has to re-read, or the lock guards a value nobody looked at again.

    `session.get(..., with_for_update=True)` does send `SELECT … FOR UPDATE`, but it leaves
    `populate_existing` off, and without it a row already in the identity map comes back
    holding the attributes it was first loaded with. Route resync walks exactly this path —
    it lists a route's trips into the session and then asks for each one under a lock — so
    it compared a stale `version` against a stale `expected_version`, they matched, and a
    dispatcher's edit committed in between was overwritten without a conflict.
    """
    trip = await make_trip(seats=5)
    trip_id = UUID(trip["trip_id"])

    async with AsyncSession(db_engine) as session:
        loaded = await TripRepository.get(session, trip_id)
        assert loaded is not None, "the row has to be in the session before the lock is asked for"
        assert loaded.version == 1

        async with db_engine.begin() as elsewhere:
            await elsewhere.execute(
                text("UPDATE trip SET version = version + 1 WHERE trip_id = :trip_id"),
                {"trip_id": trip_id},
            )

        relocked = await TripRepository.get(session, trip_id, for_update=True)

    assert relocked is not None
    assert relocked.version == 2


async def test_completed_trip_cannot_be_updated_or_rescheduled(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    db_engine: AsyncEngine,
) -> None:
    trip = await make_trip(seats=10)
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                """
                UPDATE trip_stop
                SET arrival_at = CASE WHEN arrival_at IS NULL THEN NULL ELSE now() - interval '1 hour' END,
                    departure_at = CASE WHEN departure_at IS NULL THEN NULL ELSE now() - interval '1 hour' END
                WHERE trip_id = :trip_id
                """,
            ),
            {"trip_id": trip["trip_id"]},
        )

    response = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={
            "expected_version": trip["version"],
            "definition": _definition(trip, total_seats=12, destination="Оживлённый рейс"),
        },
    )

    assert response.status_code == 409
    assert response.json()["error"] == {
        "code": "TRIP_CANNOT_UPDATE",
        "message": "завершённый рейс нельзя редактировать",
    }
    unchanged = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert unchanged.json()["version"] == trip["version"]
    assert unchanged.json()["destination"] == trip["destination"]
    public = await client.get("/api/v1/trips")
    assert all(item["trip_id"] != trip["trip_id"] for item in public.json()["items"])


async def test_create_with_past_departure_is_rejected(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    vehicle_id, driver_id = await stand_in()
    body = {
        "definition": {
            "stops": [
                {
                    "name": "A",
                    "city": "A",
                    "stop": "A",
                    "arrival_at": None,
                    "departure_at": "2000-01-01T10:00:00Z",
                    "pickup_allowed": True,
                    "dropoff_allowed": False,
                },
                {
                    "name": "B",
                    "city": "B",
                    "stop": "B",
                    "arrival_at": "2000-01-01T12:00:00Z",
                    "departure_at": None,
                    "pickup_allowed": False,
                    "dropoff_allowed": True,
                },
            ],
            "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
            "total_seats": 5,
            "vehicle_id": vehicle_id,
            "driver_id": driver_id,
        },
    }
    response = await client.post("/api/v1/admin/trips", json=body, headers=admin_headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "TRIP_VALIDATION"


def _abc_stops(*, middle_pickup: bool = True, middle_dropoff: bool = True) -> list[dict]:
    """Three stops A → B → C, with the middle one's role decided by the test."""
    return [
        {
            "name": name,
            "city": name,
            "stop": name,
            "arrival_at": None if index == 0 else f"2030-09-01T{hour:02d}:00:00Z",
            "departure_at": None if index == 2 else f"2030-09-01T{hour:02d}:00:00Z",
            "pickup_allowed": {0: True, 1: middle_pickup, 2: False}[index],
            "dropoff_allowed": {0: False, 1: middle_dropoff, 2: True}[index],
        }
        for index, (name, hour) in enumerate(zip(("A", "B", "C"), (10, 11, 12), strict=True))
    ]


async def _post_trip(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stops: list[dict],
    prices: list[dict],
    assignment: tuple[str, str],
) -> Response:
    vehicle_id, driver_id = assignment
    return await client.post(
        "/api/v1/admin/trips",
        headers=admin_headers,
        json={
            "definition": {
                "stops": stops,
                "prices": prices,
                "total_seats": 5,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        },
    )


def _price(from_position: int, to_position: int) -> dict:
    return {"from_position": from_position, "to_position": to_position, "amount": "10.00"}


async def test_create_requires_complete_od_matrix(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    response = await _post_trip(
        client,
        admin_headers,
        _abc_stops(),
        [_price(0, 1), _price(1, 2)],
        await stand_in(),
    )

    assert response.status_code == 422
    assert "пропущено: 1" in response.json()["error"]["message"]


async def test_a_fare_nobody_could_ever_buy_is_refused(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """Nobody alights at a pickup-only stop, so a fare to it is not a fare but an invented number."""
    response = await _post_trip(
        client,
        admin_headers,
        _abc_stops(middle_dropoff=False),
        [_price(0, 1), _price(0, 2), _price(1, 2)],
        await stand_in(),
    )

    assert response.status_code == 422
    assert "лишних: 1" in response.json()["error"]["message"]


async def test_a_pickup_only_stop_is_priced_only_onward(
    client: AsyncClient,
    admin_headers: dict[str, str],
    book: BookFactory,
    stand_in: StandInFactory,
) -> None:
    """The matrix asks for exactly what the trip sells — and that is exactly what it then sells."""
    stops = _abc_stops(middle_dropoff=False)
    response = await _post_trip(client, admin_headers, stops, [_price(0, 2), _price(1, 2)], await stand_in())

    assert response.status_code == 200
    trip = response.json()
    assert {(price["from_position"], price["to_position"]) for price in trip["prices"]} == {(0, 2), (1, 2)}

    assert (await book(trip["trip_id"], from_position=1, to_position=2)).status_code == 200
    interval = await client.get(
        f"/api/v1/trips/{trip['trip_id']}",
        params={
            "from_stop_id": trip["stops"][0]["trip_stop_id"],
            "to_stop_id": trip["stops"][1]["trip_stop_id"],
        },
    )
    assert interval.status_code == 404, "a boarding-only stop has no interval that ends at it"


async def test_a_technical_stop_leaves_only_the_through_fare(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """A technical stop cancels both its row and its column, leaving the one through fare."""
    stops = _abc_stops(middle_pickup=False, middle_dropoff=False)

    assert (
        await _post_trip(client, admin_headers, stops, [_price(0, 2)], await stand_in())
    ).status_code == 200
    refused = await _post_trip(client, admin_headers, stops, [_price(0, 2), _price(0, 1)], await stand_in())
    assert refused.status_code == 422


async def test_cannot_shrink_seats_below_booked(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book,
) -> None:
    trip = await make_trip(seats=5)
    await book(trip["trip_id"], seats=3)

    def payload(total_seats: int) -> dict:
        return {
            "expected_version": 1,
            "definition": _definition(trip, total_seats=total_seats),
        }

    below = await client.put(f"/api/v1/admin/trips/{trip['trip_id']}", json=payload(2), headers=admin_headers)
    assert below.status_code == 422
    assert below.json()["error"]["code"] == "TRIP_VALIDATION"

    exact = await client.put(f"/api/v1/admin/trips/{trip['trip_id']}", json=payload(3), headers=admin_headers)
    assert exact.status_code == 200
    assert exact.json()["free_seats"] == 0
    assert exact.json()["booked_seats"] == 3


async def test_cancel_hides_trip_from_public_list(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=4)

    cancelled = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    public = await client.get("/api/v1/trips")
    assert all(item["trip_id"] != trip["trip_id"] for item in public.json()["items"])


async def test_cancel_unknown_trip_is_not_found(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"

    response = await client.post(f"/api/v1/admin/trips/{unknown}/cancel", headers=admin_headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRIP_NOT_FOUND"


async def test_delete_trip_without_bookings(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=3)

    deleted = await client.request("DELETE", f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert deleted.status_code == 204

    missing = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert missing.status_code == 404


async def test_delete_cancelled_trip_without_booking_history(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=3)
    cancelled = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200

    deleted = await client.request("DELETE", f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)

    assert deleted.status_code == 204
    repeated = await client.request("DELETE", f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert repeated.status_code == 404
    assert repeated.json()["error"]["code"] == "TRIP_NOT_FOUND"


async def test_delete_completed_trip_without_booking_history(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    db_engine: AsyncEngine,
) -> None:
    trip = await make_trip(seats=3)
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                """
                UPDATE trip_stop
                SET arrival_at = CASE WHEN arrival_at IS NULL THEN NULL ELSE now() - interval '1 hour' END,
                    departure_at = CASE WHEN departure_at IS NULL THEN NULL ELSE now() - interval '1 hour' END
                WHERE trip_id = :trip_id
                """,
            ),
            {"trip_id": trip["trip_id"]},
        )

    deleted = await client.request("DELETE", f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)

    assert deleted.status_code == 204
    missing = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert missing.status_code == 404


@pytest.mark.parametrize("booking_history", ["live", "cancelled", "trip_cancelled"])
async def test_delete_trip_with_any_booking_history_is_conflict(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    booking_history: str,
) -> None:
    trip = await make_trip(seats=3)
    created = await book(trip["trip_id"], seats=1)
    booking_id = created.json()["booking_id"]

    if booking_history == "cancelled":
        cancelled = await client.post(f"/api/v1/admin/bookings/{booking_id}/cancel", headers=admin_headers)
        assert cancelled.status_code == 204
    elif booking_history == "trip_cancelled":
        cancelled = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
        assert cancelled.status_code == 200

    deleted = await client.request("DELETE", f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)

    assert deleted.status_code == 409
    assert deleted.json()["error"]["code"] == "TRIP_HAS_BOOKINGS"
    surviving_trip = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    assert surviving_trip.status_code == 200
    assert surviving_trip.json()["status"] == (
        "cancelled" if booking_history == "trip_cancelled" else "scheduled"
    )


async def test_delete_unknown_trip_is_not_found(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"

    response = await client.request("DELETE", f"/api/v1/admin/trips/{unknown}", headers=admin_headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRIP_NOT_FOUND"


async def test_admin_requires_valid_password(client: AsyncClient, make_trip: TripFactory) -> None:
    trip = await make_trip(seats=3)

    no_auth = await client.get("/api/v1/admin/trips")
    assert no_auth.status_code == 401

    wrong = await client.get(
        f"/api/v1/admin/trips/{trip['trip_id']}", headers={"Authorization": "Bearer wrong"}
    )
    assert wrong.status_code == 403


async def test_a_stop_the_bus_has_left_is_not_offered_as_a_place_to_board(
    client: AsyncClient,
    db_engine: AsyncEngine,
    make_trip: TripFactory,
) -> None:
    """What the card offers has to be what the card can sell.

    A run in progress is still on sale for the towns ahead of it, and its card lists every
    boardable stop so a passenger can move their boarding point. That list was built without
    looking at the clock, while `get_available` refuses a boarding stop whose departure has
    passed — so the card advertised its own 404, and taking the offer lost the passenger the
    whole trip rather than the one option.
    """
    trip = await make_trip(seats=10, stops=_three_stops(), prices=_three_prices())
    stops = trip["stops"]
    async with db_engine.begin() as connection:
        await connection.execute(
            text("UPDATE trip_stop SET departure_at = now() - interval '1 hour' WHERE trip_stop_id = :id"),
            {"id": UUID(stops[0]["trip_stop_id"])},
        )

    from_second = await client.get(
        f"/api/v1/trips/{trip['trip_id']}",
        params={"from_stop_id": stops[1]["trip_stop_id"], "to_stop_id": stops[2]["trip_stop_id"]},
    )
    assert from_second.status_code == 200
    offered = [option["from_stop_id"] for option in from_second.json()["origin_options"]]
    assert offered == [stops[1]["trip_stop_id"]], "only the stop still ahead of the bus"

    departed = await client.get(
        f"/api/v1/trips/{trip['trip_id']}",
        params={"from_stop_id": stops[0]["trip_stop_id"], "to_stop_id": stops[2]["trip_stop_id"]},
    )
    assert departed.status_code == 404, "and that is exactly what taking the dropped option would get"


def _three_stops() -> list[dict]:
    """A run of three towns, each hour apart, all of them still ahead."""
    departure = datetime.now(UTC) + timedelta(hours=2)
    return [
        {
            "name": "Симферополь",
            "arrival_at": None,
            "departure_at": departure.isoformat(),
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "Джанкой",
            "arrival_at": (departure + timedelta(hours=1)).isoformat(),
            "departure_at": (departure + timedelta(hours=1, minutes=10)).isoformat(),
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "Керчь",
            "arrival_at": (departure + timedelta(hours=3)).isoformat(),
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]


def _three_prices() -> list[dict]:
    """Every sellable pair of `_three_stops`, priced."""
    return [
        {"from_position": from_position, "to_position": to_position, "amount": "100.00"}
        for from_position, to_position in ((0, 1), (0, 2), (1, 2))
    ]


async def test_a_run_already_on_the_road_can_still_change_who_drives_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    stand_in: StandInFactory,
    db_engine: AsyncEngine,
) -> None:
    """The edit window closes on arrival, and that is what the refusal and the button both say.

    Editing also demanded a departure in the future, on every update rather than on the ones
    that set the schedule. A run with bookings may not have its stops touched, so its
    definition has to repeat the departure it already has — and once that moment passes, no
    edit of any kind gets through. The dispatcher whose driver falls ill mid-route reads
    «время отправления с первой остановки должно быть в будущем» about a field they did not
    touch, having been shown an «Редактировать» button that the frontend enables by arrival.
    """
    trip = await make_trip(seats=10)
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE trip_stop SET departure_at = now() - interval '1 hour' "
                "WHERE trip_id = :trip_id AND position = 0"
            ),
            {"trip_id": trip["trip_id"]},
        )
    _, replacement_driver = await stand_in()

    # The card as the dispatcher sees it now, sent back with one field changed — so the
    # schedule in the request is the one the run is already on, departure included.
    underway = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()
    definition = _definition(underway, total_seats=underway["total_seats"])
    definition["driver_id"] = replacement_driver
    swapped = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={"expected_version": underway["version"], "definition": definition},
    )

    assert swapped.status_code == 200
    assert swapped.json()["driver"]["driver_id"] == replacement_driver


async def test_a_run_already_on_the_road_cannot_be_moved_to_a_past_departure(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """The schedule is the part that still has to be in the future — and only it."""
    trip = await make_trip(seats=10)
    definition = _definition(trip, total_seats=trip["total_seats"])
    definition["stops"] = _moved_to(definition["stops"], datetime(2000, 1, 1, 10, 0, tzinfo=UTC))

    rescheduled = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={"expected_version": trip["version"], "definition": definition},
    )

    assert rescheduled.status_code == 422
    assert "в будущем" in rescheduled.json()["error"]["message"]


def _moved_to(stops: list[dict], departure: datetime) -> list[dict]:
    """Put the same stops on a new clock, an hour apart, keeping which times each one has."""
    return [
        {
            **stop,
            "arrival_at": None
            if stop["arrival_at"] is None
            else (departure + timedelta(hours=index)).isoformat(),
            "departure_at": (
                None if stop["departure_at"] is None else (departure + timedelta(hours=index)).isoformat()
            ),
        }
        for index, stop in enumerate(stops)
    ]


async def test_two_spellings_of_one_stop_are_one_stop(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """«Орёл» and «Орел» are one entry in the dictionary, so a run cannot serve both.

    The uniqueness check used to fold by lowercasing alone while the dictionary folds «ё» to
    «е» as well. A run naming both passed it and then resolved both to the same entry: two
    stops with one id and one label, priced against each other.
    """
    vehicle_id, driver_id = await stand_in()
    departure = datetime.now(UTC) + timedelta(days=1)
    stops = [
        {"name": name, "city": name, "stop": name, "arrival_at": arrival, "departure_at": departure_at}
        for name, arrival, departure_at in (
            ("Орёл", None, departure.isoformat()),
            ("Орел", (departure + timedelta(hours=1)).isoformat(), None),
        )
    ]

    response = await client.post(
        "/api/v1/admin/trips",
        json={
            "definition": {
                "stops": [
                    {**stop, "pickup_allowed": index == 0, "dropoff_allowed": index == 1}
                    for index, stop in enumerate(stops)
                ],
                "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
                "total_seats": 10,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        },
        headers=admin_headers,
    )

    assert response.status_code == 422
    assert "не должны повторяться" in response.json()["error"]["message"]


async def test_the_longest_legal_city_and_point_still_fit_the_label(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """The stored label is both names joined, and the column was sized for one of them.

    `POINT_MAX_LENGTH` bounds the city and the point separately, and validation checks each on
    its own — nobody checked their sum. «Город (Остановка)» of two long-but-legal halves is
    403 characters going into a `VARCHAR(200)`, so a request that passed every rule died on
    the column: 500 rather than 422, for input the service says is fine. The same path breaks
    a rename, which rewrites the label onto every trip and route stop of that city.
    """
    vehicle_id, driver_id = await stand_in()
    departure = datetime.now(UTC) + timedelta(days=1)
    city = "Ю" * POINT_MAX_LENGTH
    point = "Щ" * POINT_MAX_LENGTH

    created = await client.post(
        "/api/v1/admin/trips",
        json={
            "definition": {
                "stops": [
                    {
                        "name": city,
                        "city": city,
                        "stop": point,
                        "arrival_at": None,
                        "departure_at": departure.isoformat(),
                        "pickup_allowed": True,
                        "dropoff_allowed": False,
                    },
                    {
                        "name": "Ялта",
                        "city": "Ялта",
                        "stop": "Ялта",
                        "arrival_at": (departure + timedelta(hours=2)).isoformat(),
                        "departure_at": None,
                        "pickup_allowed": False,
                        "dropoff_allowed": True,
                    },
                ],
                "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
                "total_seats": 10,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        },
        headers=admin_headers,
    )

    assert created.status_code == 200, str(created.json())[:200]
    assert created.json()["stops"][0]["name"] == f"{city} ({point})"
