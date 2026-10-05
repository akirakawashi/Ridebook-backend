"""Multi-stop prices and capacity over half-open route intervals."""

import asyncio
from uuid import uuid4

from httpx import AsyncClient

from tests.conftest import PASSENGER_NAME, BookFactory, ConfirmFactory, TripFactory

THREE_STOPS = [
    {
        "name": "A",
        "city": "A",
        "stop": "A",
        "arrival_at": None,
        "departure_at": "2030-09-01T10:00:00Z",
        "pickup_allowed": True,
        "dropoff_allowed": False,
    },
    {
        "name": "B",
        "city": "B",
        "stop": "B",
        "arrival_at": "2030-09-01T11:00:00Z",
        "departure_at": "2030-09-01T11:10:00Z",
        "pickup_allowed": True,
        "dropoff_allowed": True,
    },
    {
        "name": "C",
        "city": "C",
        "stop": "C",
        "arrival_at": "2030-09-01T12:00:00Z",
        "departure_at": None,
        "pickup_allowed": False,
        "dropoff_allowed": True,
    },
]

THREE_PRICES = [
    {"from_position": 0, "to_position": 1, "amount": "40.00"},
    {"from_position": 0, "to_position": 2, "amount": "90.00"},
    {"from_position": 1, "to_position": 2, "amount": "70.00"},
]


async def _three_stop_trip(make_trip: TripFactory, *, seats: int = 5) -> dict:
    return await make_trip(seats=seats, stops=THREE_STOPS, prices=THREE_PRICES)


def _definition_from_trip(
    trip: dict,
    *,
    total_seats: int | None = None,
    price_overrides: dict[tuple[int, int], str] | None = None,
    stop_name_overrides: dict[int, str] | None = None,
) -> dict:
    price_overrides = price_overrides or {}
    stop_name_overrides = stop_name_overrides or {}
    return {
        "stops": [
            {
                "name": stop_name_overrides.get(stop["position"], stop["name"]),
                "city": stop_name_overrides.get(stop["position"], stop["city"]),
                "stop": stop_name_overrides.get(stop["position"], stop["stop"]),
                "arrival_at": stop["arrival_at"],
                "departure_at": stop["departure_at"],
                "pickup_allowed": stop["pickup_allowed"],
                "dropoff_allowed": stop["dropoff_allowed"],
            }
            for stop in trip["stops"]
        ],
        "prices": [
            {
                "from_position": price["from_position"],
                "to_position": price["to_position"],
                "amount": price_overrides.get(
                    (price["from_position"], price["to_position"]),
                    price["amount"],
                ),
            }
            for price in trip["prices"]
        ],
        "total_seats": total_seats if total_seats is not None else trip["total_seats"],
        "vehicle_id": trip["vehicle"]["vehicle_id"],
        "driver_id": trip["driver"]["driver_id"],
    }


async def test_full_od_matrix_is_exposed_as_independent_public_offers(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    trip = await _three_stop_trip(make_trip)

    assert len(trip["stops"]) == 3
    assert len(trip["segments"]) == 2
    assert len(trip["prices"]) == 3

    b_to_c = await client.get("/api/v1/trips", params={"origin": "B", "destination": "C"})
    assert b_to_c.status_code == 200
    [offer] = b_to_c.json()["items"]
    assert offer["trip_id"] == trip["trip_id"]
    assert offer["origin"] == "B"
    assert offer["destination"] == "C"
    assert offer["price"] == "70.00"
    assert offer["intermediate_stops"] == 0

    reverse = await client.get("/api/v1/trips", params={"origin": "C", "destination": "A"})
    assert reverse.status_code == 200
    assert reverse.json()["items"] == []


async def test_seat_is_reused_on_non_overlapping_ab_and_bc_intervals(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=5)
    trip_id = trip["trip_id"]

    assert (await book(trip_id, seats=5, from_position=0, to_position=1)).status_code == 200

    stops = trip["stops"]
    a_to_b = await client.get(
        f"/api/v1/trips/{trip_id}",
        params={"from_stop_id": stops[0]["trip_stop_id"], "to_stop_id": stops[1]["trip_stop_id"]},
    )
    b_to_c = await client.get(
        f"/api/v1/trips/{trip_id}",
        params={"from_stop_id": stops[1]["trip_stop_id"], "to_stop_id": stops[2]["trip_stop_id"]},
    )
    assert a_to_b.json()["free_seats"] == 0
    assert b_to_c.json()["free_seats"] == 5
    origin_options = {
        (option["from_position"], option["to_position"]): option["free_seats"]
        for option in b_to_c.json()["origin_options"]
    }
    destination_options = {
        (option["from_position"], option["to_position"]): option["free_seats"]
        for option in b_to_c.json()["destination_options"]
    }
    assert origin_options == {(0, 2): 0, (1, 2): 5}
    assert destination_options == {(1, 2): 5}

    assert (await book(trip_id, seats=5, from_position=1, to_position=2)).status_code == 200

    admin = await client.get(f"/api/v1/admin/trips/{trip_id}", headers=admin_headers)
    assert admin.status_code == 200
    payload = admin.json()
    assert [segment["booked_seats"] for segment in payload["segments"]] == [5, 5]
    assert payload["booked_seats"] == 5
    assert payload["sold_seats"] == 10


async def test_through_booking_consumes_capacity_on_every_covered_segment(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=5)
    trip_id = trip["trip_id"]

    assert (await book(trip_id, seats=3, from_position=0, to_position=2)).status_code == 200
    assert (await book(trip_id, seats=2, from_position=0, to_position=1)).status_code == 200

    overflow = await book(trip_id, seats=1, from_position=0, to_position=2)
    assert overflow.status_code == 409
    assert overflow.json()["error"]["code"] == "BOOKING_NO_SEATS_AVAILABLE"

    stops = trip["stops"]
    b_to_c = await client.get(
        f"/api/v1/trips/{trip_id}",
        params={"from_stop_id": stops[1]["trip_stop_id"], "to_stop_id": stops[2]["trip_stop_id"]},
    )
    assert b_to_c.json()["free_seats"] == 2


async def test_concurrent_non_overlapping_intervals_can_both_win(
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=1)

    ab, bc = await asyncio.gather(
        book(trip["trip_id"], from_position=0, to_position=1, phone="+79990002001"),
        book(trip["trip_id"], from_position=1, to_position=2, phone="+79990002002"),
    )
    assert ab.status_code == 200
    assert bc.status_code == 200

    through = await book(trip["trip_id"], from_position=0, to_position=2)
    assert through.status_code == 409


async def test_price_update_rejects_stale_checkout_and_preserves_booking_snapshot(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=5)
    trip_id = trip["trip_id"]
    original_offer = (
        await client.get(
            f"/api/v1/trips/{trip_id}",
            params={
                "from_stop_id": trip["stops"][1]["trip_stop_id"],
                "to_stop_id": trip["stops"][2]["trip_stop_id"],
            },
        )
    ).json()
    booked = await book(trip_id, seats=2, from_position=1, to_position=2)
    assert booked.status_code == 200
    booking_id = booked.json()["booking_id"]

    update = await client.put(
        f"/api/v1/admin/trips/{trip_id}",
        headers=admin_headers,
        json={
            "expected_version": trip["version"],
            "definition": _definition_from_trip(
                trip,
                price_overrides={(1, 2): "80.00"},
            ),
        },
    )
    assert update.status_code == 200
    assert update.json()["price_revision"] == original_offer["price_revision"] + 1

    stale = await client.post(
        "/api/v1/bookings",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "trip_id": trip_id,
            "from_stop_id": original_offer["from_stop_id"],
            "to_stop_id": original_offer["to_stop_id"],
            "verification_id": await confirm_phone(),
            "customer": PASSENGER_NAME,
            "seats_count": 1,
            "expected_unit_price": original_offer["price"],
            "expected_price_revision": original_offer["price_revision"],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "BOOKING_PRICE_CHANGED"

    listing = await client.get(f"/api/v1/admin/trips/{trip_id}/bookings", headers=admin_headers)
    stored = next(item for item in listing.json() if item["booking_id"] == booking_id)
    assert stored["unit_price"] == "70.00"
    assert stored["total_amount"] == "140.00"
    assert stored["price_revision"] == original_offer["price_revision"]


async def test_stop_changes_are_blocked_after_booking_history_exists(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip)
    assert (await book(trip["trip_id"], from_position=0, to_position=1)).status_code == 200

    response = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={
            "expected_version": trip["version"],
            "definition": _definition_from_trip(trip, stop_name_overrides={1: "B2"}),
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "TRIP_VALIDATION"


async def test_reverse_and_same_stop_intervals_are_rejected(
    client: AsyncClient,
    make_trip: TripFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    trip = await _three_stop_trip(make_trip)
    stops = trip["stops"]

    async def post(from_position: int, to_position: int):
        return await client.post(
            "/api/v1/bookings",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "trip_id": trip["trip_id"],
                "from_stop_id": stops[from_position]["trip_stop_id"],
                "to_stop_id": stops[to_position]["trip_stop_id"],
                "verification_id": await confirm_phone(),
                "customer": PASSENGER_NAME,
                "seats_count": 1,
                "expected_unit_price": "0.00",
                "expected_price_revision": trip["price_revision"],
            },
        )

    for response in await asyncio.gather(post(1, 1), post(2, 0)):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "BOOKING_INVALID_INTERVAL"


async def test_cancelling_releases_only_the_booking_interval(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=2)
    ab = await book(trip["trip_id"], seats=2, from_position=0, to_position=1)
    assert ab.status_code == 200
    assert (await book(trip["trip_id"], seats=1, from_position=1, to_position=2)).status_code == 200

    released = ab.json()["booking_id"]
    assert (
        await client.post(f"/api/v1/admin/bookings/{released}/cancel", headers=admin_headers)
    ).status_code == 204

    stops = trip["stops"]

    async def availability(from_position: int, to_position: int) -> int:
        response = await client.get(
            f"/api/v1/trips/{trip['trip_id']}",
            params={
                "from_stop_id": stops[from_position]["trip_stop_id"],
                "to_stop_id": stops[to_position]["trip_stop_id"],
            },
        )
        return response.json()["free_seats"]

    assert await availability(0, 1) == 2
    assert await availability(1, 2) == 1
    assert await availability(0, 2) == 1


async def test_non_adjacent_capacity_is_independent(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    stops = [
        {
            "name": name,
            "arrival_at": None if index == 0 else f"2030-09-01T{hour:02d}:00:00Z",
            "departure_at": None if index == 3 else f"2030-09-01T{hour:02d}:00:00Z",
            "pickup_allowed": index < 3,
            "dropoff_allowed": index > 0,
        }
        for index, (name, hour) in enumerate(zip(("A", "B", "C", "D"), (10, 11, 12, 13), strict=True))
    ]
    trip = await make_trip(seats=2, stops=stops)

    assert (await book(trip["trip_id"], seats=2, from_position=0, to_position=1)).status_code == 200
    assert (await book(trip["trip_id"], seats=2, from_position=2, to_position=3)).status_code == 200

    admin = (
        await client.get(
            f"/api/v1/admin/trips/{trip['trip_id']}",
            headers=admin_headers,
        )
    ).json()
    assert [segment["booked_seats"] for segment in admin["segments"]] == [2, 0, 2]
    assert admin["sold_seats"] == 4
    assert admin["booked_seats"] == 2


async def test_pickup_and_dropoff_rules_are_enforced(
    client: AsyncClient,
    make_trip: TripFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    stops = [dict(stop) for stop in THREE_STOPS]
    stops[1]["pickup_allowed"] = False
    stops[1]["dropoff_allowed"] = False
    trip = await make_trip(stops=stops, prices=[{"from_position": 0, "to_position": 2, "amount": "90.00"}])

    async def create(from_position: int, to_position: int):
        return await client.post(
            "/api/v1/bookings",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "trip_id": trip["trip_id"],
                "from_stop_id": trip["stops"][from_position]["trip_stop_id"],
                "to_stop_id": trip["stops"][to_position]["trip_stop_id"],
                "verification_id": await confirm_phone(),
                "customer": PASSENGER_NAME,
                "seats_count": 1,
                "expected_unit_price": "0.00",
                "expected_price_revision": trip["price_revision"],
            },
        )

    for response in await asyncio.gather(create(0, 1), create(1, 2)):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "BOOKING_INVALID_INTERVAL"


async def test_intermediate_boarding_time_can_fall_on_next_calendar_day(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    stops = [
        {
            "name": "A",
            "city": "A",
            "stop": "A",
            "arrival_at": None,
            "departure_at": "2030-08-31T23:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "B",
            "city": "B",
            "stop": "B",
            "arrival_at": "2030-09-01T00:10:00Z",
            "departure_at": "2030-09-01T00:20:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "C",
            "city": "C",
            "stop": "C",
            "arrival_at": "2030-09-01T01:30:00Z",
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]
    trip = await make_trip(stops=stops, prices=THREE_PRICES)

    response = await client.get("/api/v1/trips", params={"origin": "B", "destination": "C"})
    [offer] = response.json()["items"]
    assert offer["trip_id"] == trip["trip_id"]
    assert offer["departure_at"].startswith("2030-09-01T00:20:00")


async def test_capacity_cannot_drop_below_maximum_segment_load(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await _three_stop_trip(make_trip, seats=5)
    assert (await book(trip["trip_id"], seats=5, from_position=0, to_position=1)).status_code == 200
    assert (await book(trip["trip_id"], seats=5, from_position=1, to_position=2)).status_code == 200

    below = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={
            "expected_version": trip["version"],
            "definition": _definition_from_trip(trip, total_seats=4),
        },
    )
    assert below.status_code == 422
    assert below.json()["error"]["code"] == "TRIP_VALIDATION"

    exact = await client.put(
        f"/api/v1/admin/trips/{trip['trip_id']}",
        headers=admin_headers,
        json={
            "expected_version": trip["version"],
            "definition": _definition_from_trip(trip, total_seats=5),
        },
    )
    assert exact.status_code == 200
    assert exact.json()["sold_seats"] == 10
