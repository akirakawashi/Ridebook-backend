"""Dispatcher-facing city and stop dictionary."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.application.trips.models import TripStopDefinitionDTO
from backend.application.trips.service import TripService
from backend.application.types.naming import normalize_name
from backend.config.booking import BookingConfig
from backend.infrastructure.database.repositories import DictionaryRepository
from tests.conftest import TripFactory


async def _add_city(client: AsyncClient, headers: dict[str, str], name: str) -> dict:
    response = await client.post("/api/v1/admin/dictionary/cities", json={"name": name}, headers=headers)
    response.raise_for_status()
    return response.json()


async def test_city_is_added_and_listed(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    created = await _add_city(client, admin_headers, "Симферополь")

    assert created["name"] == "Симферополь"
    assert created["stop_count"] == 0

    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["city_id"] == created["city_id"]


async def test_stops_belong_to_their_city(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The same point name exists in two cities, and those are two different places."""
    simferopol = await _add_city(client, admin_headers, "Симферополь")
    sevastopol = await _add_city(client, admin_headers, "Севастополь")

    for city in (simferopol, sevastopol):
        added = await client.post(
            f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops",
            json={"name": "Ашан"},
            headers=admin_headers,
        )
        assert added.status_code == 200
        assert added.json()["city_id"] == city["city_id"]

    stops = await client.get(
        f"/api/v1/admin/dictionary/cities/{simferopol['city_id']}/stops",
        headers=admin_headers,
    )
    assert stops.status_code == 200
    assert [item["name"] for item in stops.json()["items"]] == ["Ашан"]
    assert stops.json()["city"]["stop_count"] == 1


async def test_duplicate_entries_are_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    city = await _add_city(client, admin_headers, "Симферополь")

    duplicate_city = await client.post(
        "/api/v1/admin/dictionary/cities",
        json={"name": "симферополь"},
        headers=admin_headers,
    )
    assert duplicate_city.status_code == 409
    assert duplicate_city.json()["error"]["code"] == "DICTIONARY_ENTRY_EXISTS"

    stop_path = f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops"
    assert (await client.post(stop_path, json={"name": "Ашан"}, headers=admin_headers)).status_code == 200
    duplicate_stop = await client.post(stop_path, json={"name": "  ашан "}, headers=admin_headers)
    assert duplicate_stop.status_code == 409

    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["stop_count"] == 1


async def test_stop_cannot_be_added_to_unknown_city(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"

    response = await client.post(
        f"/api/v1/admin/dictionary/cities/{unknown}/stops",
        json={"name": "Ашан"},
        headers=admin_headers,
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CITY_NOT_FOUND"


async def test_blank_name_is_rejected(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await client.post(
        "/api/v1/admin/dictionary/cities",
        json={"name": "   "},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_dictionary_requires_dispatcher(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/dictionary/cities")).status_code == 401
    assert (await client.post("/api/v1/admin/dictionary/cities", json={"name": "Ялта"})).status_code == 401


async def test_cities_can_be_filtered_by_name(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    await _add_city(client, admin_headers, "Симферополь")
    await _add_city(client, admin_headers, "Севастополь")
    await _add_city(client, admin_headers, "Ялта")

    response = await client.get(
        "/api/v1/admin/dictionary/cities",
        params={"query": "се"},
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert [item["name"] for item in response.json()["items"]] == ["Севастополь"]


async def test_entries_created_by_a_trip_show_up_in_the_dictionary(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A trip may still create an entry on its own: the dictionary is one and the same list."""
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")

    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)

    assert listing.status_code == 200
    by_name = {item["name"]: item for item in listing.json()["items"]}
    assert by_name["Симферополь"]["stop_count"] == 1
    assert by_name["Ялта"]["stop_count"] == 1


async def test_yo_and_ye_are_one_entry_everywhere(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """«Щёлкино» and «щелкино» are one city — when created, when searched, and when suggested."""
    await _add_city(client, admin_headers, "Щёлкино")

    duplicate = await client.post(
        "/api/v1/admin/dictionary/cities",
        json={"name": "щелкино"},
        headers=admin_headers,
    )
    assert duplicate.status_code == 409

    found = await client.get(
        "/api/v1/admin/dictionary/cities",
        params={"query": "ЩЕЛКИН"},
        headers=admin_headers,
    )
    assert [item["name"] for item in found.json()["items"]] == ["Щёлкино"]

    suggested = await client.get(
        "/api/v1/admin/dictionary/cities/suggest",
        params={"query": "щелк"},
        headers=admin_headers,
    )
    assert [item["city"] for item in suggested.json()["items"]] == ["Щёлкино"]


async def test_renaming_a_city_reaches_the_trips_that_stand_on_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A typo is fixed in the dictionary: a trip holds the city by id, so it follows on its own."""
    trip = await make_trip(origin="Симферопль (Ашан)", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферопль")

    response = await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Симферополь"

    # The trip label is a cache of the dictionary, rebuilt behind the rename.
    stops = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()[
        "stops"
    ]
    assert stops[0]["name"] == "Симферополь (Ашан)"
    assert stops[0]["city"] == "Симферополь"

    # And the point of it all: the trip is now found by the corrected spelling.
    found = await client.get("/api/v1/trips", params={"origin": "Симферополь"})
    assert [item["trip_id"] for item in found.json()["items"]] == [trip["trip_id"]]


async def test_renaming_a_stop_rebuilds_the_label_around_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(origin="Симферополь (Ашн)", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферополь")
    stops = (
        await client.get(f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops", headers=admin_headers)
    ).json()
    stop = next(item for item in stops["items"] if item["name"] == "Ашн")

    response = await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops/{stop['stop_id']}",
        json={"name": "Ашан"},
        headers=admin_headers,
    )

    assert response.status_code == 200
    trip_stops = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()[
        "stops"
    ]
    assert trip_stops[0]["name"] == "Симферополь (Ашан)"
    assert trip_stops[0]["stop"] == "Ашан"


async def test_renaming_into_an_existing_entry_is_refused_rather_than_merged(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """Merging is a separate operation with rules of its own; entries must never merge silently."""
    typo = await _add_city(client, admin_headers, "Симферопль")
    await _add_city(client, admin_headers, "Симферополь")

    response = await client.patch(
        f"/api/v1/admin/dictionary/cities/{typo['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DICTIONARY_ENTRY_EXISTS"


async def test_unused_city_is_deleted_with_its_stops(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    city = await _add_city(client, admin_headers, "Симферопль")
    await client.post(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops",
        json={"name": "Ашан"},
        headers=admin_headers,
    )

    response = await client.delete(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}", headers=admin_headers
    )

    assert response.status_code == 204
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    assert listing.json()["total"] == 0


async def test_city_with_trips_cannot_be_deleted_and_says_how_many(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    await make_trip(origin="Симферополь (Ашан)", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферополь")

    assert city["in_use"] is True

    response = await client.delete(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}", headers=admin_headers
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DICTIONARY_ENTRY_IN_USE"
    assert "рейсов — 1" in response.json()["error"]["message"]


async def test_stop_of_a_foreign_city_is_not_found(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A stop lives inside its own city, and does not exist at another city's address."""
    simferopol = await _add_city(client, admin_headers, "Симферополь")
    sevastopol = await _add_city(client, admin_headers, "Севастополь")
    stop = (
        await client.post(
            f"/api/v1/admin/dictionary/cities/{simferopol['city_id']}/stops",
            json={"name": "Ашан"},
            headers=admin_headers,
        )
    ).json()

    response = await client.delete(
        f"/api/v1/admin/dictionary/cities/{sevastopol['city_id']}/stops/{stop['stop_id']}",
        headers=admin_headers,
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "STOP_NOT_FOUND"


async def test_dictionary_corrections_are_written_to_the_audit_log(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    city = await _add_city(client, admin_headers, "Симферопль")
    await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    journal = await client.get(
        "/api/v1/admin/audit", params={"target": city["city_id"]}, headers=admin_headers
    )

    entries = journal.json()["items"]
    assert [entry["action"] for entry in entries] == ["dictionary_updated"]
    assert entries[0]["before"]["name"] == "Симферопль"
    assert entries[0]["after"]["name"] == "Симферополь"


async def test_renaming_collides_under_the_same_folding_as_creating(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """«Щёлкино» and «щелкино» are one entry when renaming too, not only when creating."""
    other = await _add_city(client, admin_headers, "Ялта")
    await _add_city(client, admin_headers, "Щёлкино")

    response = await client.patch(
        f"/api/v1/admin/dictionary/cities/{other['city_id']}",
        json={"name": "щелкино"},
        headers=admin_headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DICTIONARY_ENTRY_EXISTS"


async def test_renaming_updates_the_key_the_search_reads(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """After a rename the entry is found by its new spelling, folded just as leniently."""
    city = await _add_city(client, admin_headers, "Симферопль")

    await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Щёлкино"},
        headers=admin_headers,
    )

    found = await client.get(
        "/api/v1/admin/dictionary/cities",
        params={"query": "щелк"},
        headers=admin_headers,
    )

    assert [item["name"] for item in found.json()["items"]] == ["Щёлкино"]


async def test_renaming_a_city_carries_its_own_unnamed_point_along(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A city with no point of its own is stored with a stop of the same name, which must follow it.

    Otherwise correcting «Симферопль» to «Симферополь» turns the trip label into
    «Симферополь (Симферопль)» — the very typo comes back on screen, sideways.
    """
    trip = await make_trip(origin="Симферопль", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферопль")

    await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    stops = (
        await client.get(f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops", headers=admin_headers)
    ).json()
    assert [item["name"] for item in stops["items"]] == ["Симферополь"]

    trip_stops = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()[
        "stops"
    ]
    assert trip_stops[0]["name"] == "Симферополь"


async def test_renaming_a_city_reaches_route_templates_too(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A route stores the stop label too, or the route list would keep showing the old spelling."""
    definition = {
        "name": "Утренний",
        "stops": [
            {
                "city": "Симферопль",
                "stop": "Ашан",
                "arrival_time": None,
                "departure_time": "08:00:00",
                "day_offset": 0,
                "pickup_allowed": True,
                "dropoff_allowed": False,
            },
            {
                "city": "Ялта",
                "stop": "Ялта",
                "arrival_time": "10:00:00",
                "departure_time": None,
                "day_offset": 0,
                "pickup_allowed": False,
                "dropoff_allowed": True,
            },
        ],
        "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
        "total_seats": 20,
    }
    route = (
        await client.post("/api/v1/admin/routes", json={"definition": definition}, headers=admin_headers)
    ).json()
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферопль")

    await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    stops = (await client.get(f"/api/v1/admin/routes/{route['route_id']}", headers=admin_headers)).json()[
        "stops"
    ]
    assert stops[0]["name"] == "Симферополь (Ашан)"
    routes = await client.get("/api/v1/admin/routes", headers=admin_headers)
    assert routes.json()["items"][0]["origin"] == "Симферополь (Ашан)"


async def test_fixing_only_the_capitals_of_a_city_is_allowed(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """«щелкино» → «Щёлкино» is the same entry, not a taken name — or capitals could never be fixed."""
    trip = await make_trip(origin="щелкино", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "щелкино")

    response = await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Щёлкино"},
        headers=admin_headers,
    )

    assert response.status_code == 200
    trip_stops = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()[
        "stops"
    ]
    assert trip_stops[0]["name"] == "Щёлкино"


async def test_own_point_keeps_its_name_when_the_city_already_holds_that_spelling(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """Two genuinely different entries must not merge silently, not even for a tidier label."""
    await make_trip(origin="Симферопль", destination="Ялта")
    listing = await client.get("/api/v1/admin/dictionary/cities", headers=admin_headers)
    city = next(item for item in listing.json()["items"] if item["name"] == "Симферопль")
    await client.post(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    await client.patch(
        f"/api/v1/admin/dictionary/cities/{city['city_id']}",
        json={"name": "Симферополь"},
        headers=admin_headers,
    )

    stops = (
        await client.get(f"/api/v1/admin/dictionary/cities/{city['city_id']}/stops", headers=admin_headers)
    ).json()
    assert sorted(item["name"] for item in stops["items"]) == ["Симферопль", "Симферополь"]


async def test_new_cities_are_always_introduced_in_the_same_order(
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever writes a trip introduces unfamiliar cities alphabetically, not as they are listed.

    Resolving a name inserts it when it is new, and an insert waits on another transaction's
    uncommitted row in the same unique index. Two batches introducing «Джанкой» and
    «Мелитополь» in opposite orders therefore wait on each other until PostgreSQL kills one —
    which the passenger reads as the database being unavailable. Sorting is what makes the
    two walks agree, so nothing here cares which order the stops were listed in.
    """
    asked: list[str] = []
    resolve_city = DictionaryRepository.get_or_create_city

    async def record(session: AsyncSession, *, name: str) -> object:
        asked.append(name)
        return await resolve_city(session, name=name)

    monkeypatch.setattr(DictionaryRepository, "get_or_create_city", record)
    departure = datetime.now(UTC) + timedelta(days=1)
    stops = tuple(
        TripStopDefinitionDTO(
            name=city,
            city=city,
            stop=city,
            arrival_at=None if index == 0 else departure + timedelta(hours=index),
            departure_at=None if index == 2 else departure + timedelta(hours=index),
            pickup_allowed=index != 2,
            dropoff_allowed=index != 0,
        )
        for index, city in enumerate(["Ялта", "Мелитополь", "джанкой"])
    )

    async with AsyncSession(db_engine) as session:
        await TripService(session, BookingConfig())._read_dictionary(stops)

    # Compared folded: the dictionary reads a lower-case and a capitalised spelling as one
    # name, so an order that depends on which one was typed is not an order the other
    # transaction will agree on.
    assert asked == sorted(asked, key=normalize_name), "listed last to first, introduced first to last"
