"""Vehicle registry: identity by plate, capacity as a default, retirement instead of deletion."""

from uuid import uuid4

import pytest
from httpx import AsyncClient, HTTPStatusError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.application.vehicles import normalize_plate
from backend.infrastructure.database.repositories import VehicleRepository
from tests.conftest import TripFactory, captured_statements


def _definition(
    name: str = "Mercedes-Benz Viano",
    plate: str = "х333хх82",
    seats: int = 8,
    **overrides: object,
) -> dict:
    return {
        "name": name,
        "description": "Белый, кондиционер, багажное отделение",
        "plate": plate,
        "seats": seats,
        "photos": [],
        "is_public": True,
        **overrides,
    }


async def _create(client: AsyncClient, headers: dict[str, str], definition: dict | None = None) -> dict:
    response = await client.post(
        "/api/v1/admin/vehicles",
        json={"definition": definition or _definition()},
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("х333хх82", "X333XX82"),
        ("х333хх82", "Х333ХХ82"),
        ("х333хх82", " х 333 хх 82 "),
        ("а001аа82", "A001AA82"),
        ("е777кх777", "E777KX777"),
    ],
)
def test_the_same_plate_written_differently_is_one_key(first: str, second: str) -> None:
    """Latin, Cyrillic, spaces and capitals all describe one and the same vehicle."""
    assert normalize_plate(first) == normalize_plate(second)


def test_different_plates_keep_different_keys() -> None:
    assert normalize_plate("х333хх82") != normalize_plate("х333хх83")
    assert normalize_plate("х333хх82") != normalize_plate("у333хх82")


async def test_vehicle_is_created_and_listed(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    vehicle = await _create(client, admin_headers)

    assert vehicle["name"] == "Mercedes-Benz Viano"
    assert vehicle["plate"] == "х333хх82"
    assert vehicle["seats"] == 8
    assert vehicle["is_archived"] is False

    listing = await client.get("/api/v1/admin/vehicles", headers=admin_headers)
    assert listing.status_code == 200
    assert [item["vehicle_id"] for item in listing.json()["items"]] == [vehicle["vehicle_id"]]


async def test_the_same_bus_cannot_be_entered_twice(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The same plate typed in Latin is the same bus, not a second one."""
    await _create(client, admin_headers)

    duplicate = await client.post(
        "/api/v1/admin/vehicles",
        json={"definition": _definition(name="Другая машина", plate="X333XX82")},
        headers=admin_headers,
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "VEHICLE_PLATE_TAKEN"


async def test_a_plate_of_separators_is_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await client.post(
        "/api/v1/admin/vehicles",
        json={"definition": _definition(plate="  - - ")},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_vehicle_is_updated_and_keeps_its_plate(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    vehicle = await _create(client, admin_headers)

    updated = await client.put(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}",
        json={"definition": _definition(name="Mercedes-Benz Vito", seats=7)},
        headers=admin_headers,
    )

    assert updated.status_code == 200
    assert updated.json()["name"] == "Mercedes-Benz Vito"
    assert updated.json()["seats"] == 7


async def test_editing_does_not_collide_with_its_own_plate(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    vehicle = await _create(client, admin_headers)

    same_plate_other_case = await client.put(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}",
        json={"definition": _definition(plate="X333XX82")},
        headers=admin_headers,
    )

    assert same_plate_other_case.status_code == 200


async def test_archived_vehicle_leaves_the_picker_but_stays_findable(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    vehicle = await _create(client, admin_headers)

    archived = await client.post(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )
    assert archived.status_code == 200
    assert archived.json()["is_archived"] is True

    default_listing = await client.get("/api/v1/admin/vehicles", headers=admin_headers)
    assert default_listing.json()["items"] == []

    with_archived = await client.get(
        "/api/v1/admin/vehicles",
        params={"include_archived": "true"},
        headers=admin_headers,
    )
    assert [item["vehicle_id"] for item in with_archived.json()["items"]] == [vehicle["vehicle_id"]]

    restored = await client.post(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}/archive",
        json={"archived": False},
        headers=admin_headers,
    )
    assert restored.json()["is_archived"] is False


async def test_vehicles_are_searched_by_name_and_by_plate(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    viano = await _create(client, admin_headers)
    sprinter = await _create(
        client,
        admin_headers,
        _definition(name="Mercedes-Benz Sprinter", plate="а001аа82", seats=19),
    )

    by_name = await client.get("/api/v1/admin/vehicles", params={"query": "sprinter"}, headers=admin_headers)
    assert [item["vehicle_id"] for item in by_name.json()["items"]] == [sprinter["vehicle_id"]]

    by_plate = await client.get("/api/v1/admin/vehicles", params={"query": "333"}, headers=admin_headers)
    assert [item["vehicle_id"] for item in by_plate.json()["items"]] == [viano["vehicle_id"]]


async def test_a_plate_is_found_however_it_is_typed(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """Search must fold a plate the way uniqueness folds it, or the two disagree about one bus."""
    viano = await _create(client, admin_headers)

    for typed in ("X333XX82", "х333хх82", "Х333", "x333", " х 333 "):
        found = await client.get("/api/v1/admin/vehicles", params={"query": typed}, headers=admin_headers)
        assert [item["vehicle_id"] for item in found.json()["items"]] == [viano["vehicle_id"]], typed


async def test_a_wildcard_in_a_plate_search_matches_literally(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    await _create(client, admin_headers)

    found = await client.get("/api/v1/admin/vehicles", params={"query": "%"}, headers=admin_headers)

    assert found.json()["items"] == []


async def test_photos_keep_the_order_they_were_given(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The order is the order the site pages through, and the first shot is the cover."""
    photos = ["/api/v1/media/one", "/api/v1/media/two", "/api/v1/media/three"]

    created = await _create(client, admin_headers, _definition(photos=photos))

    assert created["photos"] == photos
    [item] = (await client.get("/api/v1/vehicles")).json()["items"]
    assert item["photos"] == photos


async def test_blank_and_repeated_photos_are_dropped(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The same shot twice reads as a gallery arrow that is stuck."""
    created = await _create(
        client,
        admin_headers,
        _definition(photos=["/api/v1/media/one", "   ", "/api/v1/media/one", "/api/v1/media/two"]),
    )

    assert created["photos"] == ["/api/v1/media/one", "/api/v1/media/two"]


async def test_more_photos_than_a_gallery_holds_are_refused(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    response = await client.post(
        "/api/v1/admin/vehicles",
        json={"definition": _definition(photos=[f"/api/v1/media/{index}" for index in range(9)])},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_an_executable_photo_link_is_refused(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.post(
        "/api/v1/admin/vehicles",
        json={"definition": _definition(photos=["javascript:alert(1)"])},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_unknown_vehicle_is_not_found(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await client.get(
        "/api/v1/admin/vehicles/00000000-0000-0000-0000-000000000000",
        headers=admin_headers,
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "VEHICLE_NOT_FOUND"


async def test_registry_requires_dispatcher(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/vehicles")).status_code == 401
    assert (
        await client.post("/api/v1/admin/vehicles", json={"definition": _definition()})
    ).status_code == 401


async def test_showcase_shows_only_public_vehicles_in_service(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The fleet assembles itself: the tick on the card is the only place it is entered."""
    shown = await _create(client, admin_headers)
    hidden = await _create(
        client,
        admin_headers,
        _definition(name="Служебная", plate="а001аа82", is_public=False),
    )
    retired = await _create(
        client,
        admin_headers,
        _definition(name="Списанная", plate="в002вв82"),
    )
    await client.post(
        f"/api/v1/admin/vehicles/{retired['vehicle_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    response = await client.get("/api/v1/vehicles")

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["vehicle_id"] for item in items] == [shown["vehicle_id"]]
    assert hidden["vehicle_id"] not in {item["vehicle_id"] for item in items}


async def test_showcase_hides_the_plate_and_dispatch_flags(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A showcase is not a registry: the plate has no business being on it."""
    await _create(client, admin_headers)

    [item] = (await client.get("/api/v1/vehicles")).json()["items"]

    assert set(item) == {"vehicle_id", "name", "description", "seats", "photos"}


async def test_showcase_needs_no_dispatcher(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/vehicles")).status_code == 200


async def test_a_trip_tells_the_passenger_which_bus_meets_them(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """This is the point of the whole thing: «a white Mercedes Viano, plate х333хх82, is waiting»."""
    vehicle = await _create(client, admin_headers)

    trip = await make_trip(vehicle_id=vehicle["vehicle_id"])

    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()
    assert offer["vehicle"] == {
        "vehicle_id": vehicle["vehicle_id"],
        "name": "Mercedes-Benz Viano",
        "plate": "х333хх82",
        "photos": [],
    }

    [card] = (await client.get("/api/v1/trips")).json()["items"]
    assert card["vehicle"]["plate"] == "х333хх82"


async def test_a_trip_cannot_be_created_without_a_vehicle(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A trip with no vehicle means seats nobody counted and a bus nobody can look for."""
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
        "vehicle_id": None,
        "driver_id": ordinary["driver"]["driver_id"],
    }

    refused = await client.post("/api/v1/admin/trips", json={"definition": definition}, headers=admin_headers)

    assert refused.status_code == 422


async def test_the_photos_reach_the_passenger_choosing_the_seat(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A plate identifies the bus only to someone who reads plates; a photo does it for everyone.

    The whole gallery goes out, in order: the outside answers «which one is mine» and the
    inside answers «what am I riding in», and both are asked before buying, not after.
    """
    vehicle = await _create(
        client,
        admin_headers,
        _definition(photos=["/api/v1/media/cover.jpg", "/api/v1/media/salon.jpg"]),
    )
    trip = await make_trip(vehicle_id=vehicle["vehicle_id"])

    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    assert offer["vehicle"]["photos"] == ["/api/v1/media/cover.jpg", "/api/v1/media/salon.jpg"]


async def test_a_vehicle_hidden_from_the_fleet_page_still_shows_its_photo(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """`is_public` is about the fleet on the About page, not about recognising your own bus."""
    vehicle = await _create(
        client,
        admin_headers,
        _definition(photos=["/api/v1/media/cover.jpg"], is_public=False),
    )
    trip = await make_trip(vehicle_id=vehicle["vehicle_id"])

    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    assert offer["vehicle"]["photos"] == ["/api/v1/media/cover.jpg"]
    shown = (await client.get("/api/v1/vehicles")).json()["items"]
    assert shown == [], "and the fleet on the site does not show it"


async def test_the_listing_stays_light_and_carries_no_photos(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """Twenty cards' worth of unresized phone photos is not a search page, it is the end of one.

    Pinned down on purpose: in the feed a vehicle is rebuilt from a lean joined row, and
    putting photos back there has to be a decision rather than a slip of the model.
    """
    vehicle = await _create(client, admin_headers, _definition(photos=["/api/v1/media/cover.jpg"]))
    await make_trip(vehicle_id=vehicle["vehicle_id"])

    [card] = (await client.get("/api/v1/trips")).json()["items"]

    assert card["vehicle"]["name"] == "Mercedes-Benz Viano"
    assert card["vehicle"]["photos"] == []


async def test_the_passenger_is_never_shown_the_operators_own_notes(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """A trip card says how to recognise the bus and nothing the operator wrote for themselves."""
    vehicle = await _create(client, admin_headers)

    trip = await make_trip(vehicle_id=vehicle["vehicle_id"])

    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()
    assert set(offer["vehicle"]) == {"vehicle_id", "name", "plate", "photos"}


async def test_an_unknown_vehicle_cannot_be_assigned(make_trip: TripFactory) -> None:
    with pytest.raises(HTTPStatusError) as failure:
        await make_trip(vehicle_id=str(uuid4()))

    assert failure.value.response.status_code == 422


async def test_a_retired_vehicle_cannot_be_assigned_but_keeps_the_trips_it_ran(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """Retiring a bus takes it out of the pickers without locking the trip it is already running."""
    vehicle = await _create(client, admin_headers)
    trip = await make_trip(vehicle_id=vehicle["vehicle_id"])
    await client.post(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    detail = (await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)).json()
    definition = {
        "stops": [
            {
                "city": stop["city"],
                "stop": stop["stop"],
                "arrival_at": stop["arrival_at"],
                "departure_at": stop["departure_at"],
                "pickup_allowed": stop["pickup_allowed"],
                "dropoff_allowed": stop["dropoff_allowed"],
            }
            for stop in detail["stops"]
        ],
        "prices": [
            {"from_position": price["from_position"], "to_position": price["to_position"], "amount": "150.00"}
            for price in detail["prices"]
        ],
        "total_seats": detail["total_seats"],
        "vehicle_id": vehicle["vehicle_id"],
        "driver_id": detail["driver"]["driver_id"],
    }

    repriced = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        json={"expected_version": detail["version"], "definition": definition},
        headers=admin_headers,
    )
    assert repriced.status_code == 200, repriced.text
    assert repriced.json()["vehicle"]["vehicle_id"] == vehicle["vehicle_id"]

    with pytest.raises(HTTPStatusError) as refused:
        await make_trip(departure_at="2030-10-01T08:00:00Z", vehicle_id=vehicle["vehicle_id"])
    assert refused.value.response.status_code == 422
    assert "списано" in refused.value.response.json()["error"]["message"]


async def test_renaming_a_vehicle_keeps_its_search_key_in_step(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The name key is stored next to the name and has to be rewritten along with it."""
    vehicle = await _create(client, admin_headers)

    await client.put(
        f"/api/v1/admin/vehicles/{vehicle['vehicle_id']}",
        json={"definition": _definition(name="Мерседес Вито ЁЖ")},
        headers=admin_headers,
    )

    found = await client.get("/api/v1/admin/vehicles", params={"query": "вито еж"}, headers=admin_headers)
    assert [item["name"] for item in found.json()["items"]] == ["Мерседес Вито ЁЖ"]

    gone = await client.get("/api/v1/admin/vehicles", params={"query": "viano"}, headers=admin_headers)
    assert gone.json()["items"] == []


async def test_the_vehicle_listing_is_ordered_by_something_no_two_rows_share(
    db_engine: AsyncEngine,
) -> None:
    """Offset paging cuts on the order, so the order has to be total — and this is not visible.

    Nothing makes a bus name unique, and a park holding several identical Sprinters is
    ordinary. Ordered by `(is_archived, name_key)` alone, rows equal on both are arranged
    however the database feels like at the moment of each query, and it is under no obligation
    to feel the same way twice: one bus comes back on the next page, another is on no page at
    all. That cannot be provoked from outside on demand — a small table answers the same way
    every time — so what is checked is the statement, the way the admin-listing test above
    checks for its materialized CTE. Every other listing here ends on its id.
    """
    with captured_statements() as statements:
        async with AsyncSession(db_engine) as session:
            await VehicleRepository.list_page(
                session,
                query=None,
                plate_fragment=None,
                include_archived=True,
                limit=2,
                offset=0,
            )

    [listing] = [statement for statement in statements if "ORDER BY" in statement]
    ordering = listing.split("ORDER BY")[1].split("LIMIT")[0].strip()
    assert ordering.endswith("vehicle.vehicle_id"), ordering
