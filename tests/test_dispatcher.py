"""Dispatcher oversight: booking list, cancellation, trip-cancel cascade, and the audit log."""

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.api.dependencies.dispatcher import password_matches
from tests.conftest import BookFactory, TripFactory

#: A password a Russian-speaking dispatcher would plausibly be given.
CYRILLIC_PASSWORD = "Автобус2024"


async def _audit(client: AsyncClient, admin_headers: dict[str, str]) -> list[dict]:
    response = await client.get("/api/v1/admin/audit", headers=admin_headers)
    assert response.status_code == 200
    return response.json()["items"]


def _find(entries: list[dict], action: str, target_id: str) -> dict | None:
    return next((e for e in entries if e["action"] == action and e["target_id"] == target_id), None)


async def test_list_trip_bookings_returns_all_bookings(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=5)
    await book(trip["trip_id"], seats=2)
    await book(trip["trip_id"], seats=1)

    listing = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}/bookings", headers=admin_headers)
    assert listing.status_code == 200
    bookings = listing.json()
    assert len(bookings) == 2
    assert all(b["status"] == "confirmed" for b in bookings)


async def test_list_bookings_for_unknown_trip_is_not_found(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"
    response = await client.get(f"/api/v1/admin/trips/{unknown}/bookings", headers=admin_headers)
    assert response.status_code == 404


async def test_global_booking_listing_paginates_filters_and_includes_route_context(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    multi_stop_trip = await make_trip(
        seats=5,
        stops=[
            {
                "name": "Севастополь",
                "arrival_at": None,
                "departure_at": "2030-09-01T08:00:00Z",
                "pickup_allowed": True,
                "dropoff_allowed": False,
            },
            {
                "name": "Симферополь",
                "arrival_at": "2030-09-01T10:00:00Z",
                "departure_at": "2030-09-01T10:20:00Z",
                "pickup_allowed": True,
                "dropoff_allowed": True,
            },
            {
                "name": "Ялта",
                "arrival_at": "2030-09-01T12:00:00Z",
                "departure_at": None,
                "pickup_allowed": False,
                "dropoff_allowed": True,
            },
        ],
    )
    other_trip = await make_trip(seats=5, origin="Москва", destination="Казань")
    interval_booking = await book(multi_stop_trip["trip_id"], from_position=1, to_position=2)
    first_other = await book(other_trip["trip_id"])
    await book(other_trip["trip_id"])
    await client.post(
        f"/api/v1/admin/bookings/{first_other.json()['booking_id']}/cancel",
        headers=admin_headers,
    )

    first_page = await client.get(
        "/api/v1/admin/bookings",
        params={"limit": 2},
        headers=admin_headers,
    )
    assert first_page.status_code == 200
    payload = first_page.json()
    assert payload["total"] == 3
    assert len(payload["items"]) == 2
    assert all(item["trip"]["stops"] for item in payload["items"])

    second_page = await client.get(
        "/api/v1/admin/bookings",
        params={"limit": 2, "offset": 2},
        headers=admin_headers,
    )
    assert len(second_page.json()["items"]) == 1

    route_search = await client.get(
        "/api/v1/admin/bookings",
        params={"query": "Севастополь"},
        headers=admin_headers,
    )
    assert route_search.json()["total"] == 1
    assert route_search.json()["items"][0]["booking_id"] == interval_booking.json()["booking_id"]

    booking_id_search = await client.get(
        "/api/v1/admin/bookings",
        params={"query": interval_booking.json()["booking_id"]},
        headers=admin_headers,
    )
    assert booking_id_search.json()["total"] == 1
    assert booking_id_search.json()["items"][0]["booking_id"] == interval_booking.json()["booking_id"]

    trip_id_search = await client.get(
        "/api/v1/admin/bookings",
        params={"query": multi_stop_trip["trip_id"]},
        headers=admin_headers,
    )
    assert trip_id_search.json()["total"] == 1
    assert trip_id_search.json()["items"][0]["booking_id"] == interval_booking.json()["booking_id"]

    cancelled = await client.get(
        "/api/v1/admin/bookings",
        params={"status": "cancelled"},
        headers=admin_headers,
    )
    assert cancelled.json()["total"] == 1
    assert cancelled.json()["items"][0]["status"] == "cancelled"


async def test_the_departure_window_means_the_same_on_both_dispatcher_pages(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """One word, one window: `departure_to` leaves out a departure standing exactly on it.

    Trips compared it strictly and bookings inclusively, so a dispatcher checking the two
    pages for one and the same day got two different answers about the midnight run.
    """
    inside = await make_trip(origin="Ялта", departure_at="2030-09-01T10:00:00Z")
    at_the_edge = await make_trip(origin="Керчь", departure_at="2030-09-02T00:00:00Z")
    booked_inside = await book(inside["trip_id"])
    await book(at_the_edge["trip_id"])

    day = {"departure_from": "2030-09-01T00:00:00Z", "departure_to": "2030-09-02T00:00:00Z"}
    bookings = await client.get("/api/v1/admin/bookings", params=day, headers=admin_headers)
    trips = await client.get("/api/v1/admin/trips", params=day, headers=admin_headers)

    assert bookings.status_code == 200
    assert [item["booking_id"] for item in bookings.json()["items"]] == [
        booked_inside.json()["booking_id"],
    ]
    assert [item["trip_id"] for item in trips.json()["items"]] == [inside["trip_id"]]


async def test_global_booking_listing_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/api/v1/admin/bookings")
    assert response.status_code == 401


async def test_dispatcher_cancel_frees_seat_and_writes_audit(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=4)
    created = await book(trip["trip_id"], seats=2, phone="+79997770001")
    booking_id = created.json()["booking_id"]

    cancelled = await client.post(f"/api/v1/admin/bookings/{booking_id}/cancel", headers=admin_headers)
    assert cancelled.status_code == 204
    assert (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()["free_seats"] == 4

    entry = _find(await _audit(client, admin_headers), "booking_cancelled", booking_id)
    assert entry is not None
    assert entry["target_type"] == "booking"
    assert entry["before"]["status"] != "cancelled"
    assert entry["after"]["status"] == "cancelled"
    # Whose booking it was, not which row it was: months later nobody can look up an id.
    assert entry["before"]["customer_name"] == "Пассажиров Пётр Петрович"
    assert entry["before"]["customer_phone"] == "+7 999 777-00-01"

    again = await client.post(f"/api/v1/admin/bookings/{booking_id}/cancel", headers=admin_headers)
    assert again.status_code == 204


async def test_dispatcher_cancel_unknown_booking_is_not_found(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"
    response = await client.post(f"/api/v1/admin/bookings/{unknown}/cancel", headers=admin_headers)
    assert response.status_code == 404


async def test_dispatcher_cannot_cancel_booking_after_selected_arrival(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    db_engine: AsyncEngine,
) -> None:
    trip = await make_trip(seats=3)
    created = await book(trip["trip_id"])
    booking_id = created.json()["booking_id"]

    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                """
                UPDATE booking
                SET departure_at = now() - interval '2 hours',
                    arrival_at = now() - interval '1 hour'
                WHERE booking_id = :booking_id
                """,
            ),
            {"booking_id": booking_id},
        )

    booking_cancel = await client.post(f"/api/v1/admin/bookings/{booking_id}/cancel", headers=admin_headers)
    assert booking_cancel.status_code == 409
    assert booking_cancel.json()["error"]["code"] == "BOOKING_CANNOT_CANCEL"

    bookings_after = await client.get(
        f"/api/v1/admin/trips/{trip['trip_id']}/bookings", headers=admin_headers
    )
    assert bookings_after.json()[0]["status"] == "confirmed"


async def test_dispatcher_can_cancel_booking_after_departure_before_arrival(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    db_engine: AsyncEngine,
) -> None:
    trip = await make_trip(seats=2)
    created = await book(trip["trip_id"])
    booking_id = created.json()["booking_id"]
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE booking SET departure_at = now() - interval '1 hour' WHERE booking_id = :booking_id"
            ),
            {"booking_id": booking_id},
        )

    cancelled = await client.post(f"/api/v1/admin/bookings/{booking_id}/cancel", headers=admin_headers)

    assert cancelled.status_code == 204
    bookings = (
        await client.get(f"/api/v1/admin/trips/{trip['trip_id']}/bookings", headers=admin_headers)
    ).json()
    assert bookings[0]["status"] == "cancelled"


async def test_dispatcher_cannot_cancel_completed_trip_or_change_its_bookings(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    db_engine: AsyncEngine,
) -> None:
    trip = await make_trip(seats=3)
    created = await book(trip["trip_id"])
    booking_id = created.json()["booking_id"]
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

    response = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "TRIP_CANNOT_CANCEL"
    trip_after = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}", headers=admin_headers)
    bookings_after = await client.get(
        f"/api/v1/admin/trips/{trip['trip_id']}/bookings", headers=admin_headers
    )
    assert trip_after.json()["status"] == "scheduled"
    assert bookings_after.json()[0]["booking_id"] == booking_id
    assert bookings_after.json()[0]["status"] == "confirmed"


async def test_dispatcher_can_cancel_trip_while_it_is_in_progress(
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
                SET departure_at = now() - interval '1 hour'
                WHERE trip_id = :trip_id AND position = 0
                """,
            ),
            {"trip_id": trip["trip_id"]},
        )

    cancelled = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


async def test_cancel_trip_is_idempotent_and_audited_once(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trip = await make_trip(seats=3)

    first = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
    second = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "cancelled"
    entries = [
        entry
        for entry in await _audit(client, admin_headers)
        if entry["action"] == "trip_cancelled" and entry["target_id"] == trip["trip_id"]
    ]
    assert len(entries) == 1


async def test_cancel_trip_cascades_only_to_active_bookings(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """Cancelling a trip releases the live bookings and leaves the ones already out of play alone.

    The booking cancelled beforehand keeps the moment it was cancelled at: the cascade must
    pass over it, not cancel it a second time and overwrite when it actually happened.
    """
    trip = await make_trip(seats=8)
    live = await book(trip["trip_id"], seats=2)
    already_cancelled = await book(trip["trip_id"], seats=1)

    async def trip_bookings() -> dict[str, dict]:
        response = await client.get(f"/api/v1/admin/trips/{trip['trip_id']}/bookings", headers=admin_headers)
        return {booking["booking_id"]: booking for booking in response.json()}

    dropped = already_cancelled.json()["booking_id"]
    assert (
        await client.post(f"/api/v1/admin/bookings/{dropped}/cancel", headers=admin_headers)
    ).status_code == 204
    cancelled_at = (await trip_bookings())[dropped]["cancelled_at"]

    cancelled = await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)
    assert cancelled.status_code == 200

    by_id = await trip_bookings()
    assert by_id[live.json()["booking_id"]]["status"] == "cancelled"
    assert by_id[dropped]["status"] == "cancelled"
    assert by_id[dropped]["cancelled_at"] == cancelled_at


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/admin/trips/00000000-0000-0000-0000-000000000000/cancel"),
        ("DELETE", "/api/v1/admin/trips/00000000-0000-0000-0000-000000000000"),
        ("POST", "/api/v1/admin/bookings/00000000-0000-0000-0000-000000000000/cancel"),
    ],
)
async def test_destructive_dispatcher_operations_require_authentication(
    client: AsyncClient,
    method: str,
    path: str,
) -> None:
    unauthenticated = await client.request(method, path)
    forbidden = await client.request(method, path, headers={"Authorization": "Bearer wrong"})

    assert unauthenticated.status_code == 401
    assert forbidden.status_code == 403


@pytest.mark.parametrize("password", ["é", CYRILLIC_PASSWORD])
async def test_a_password_that_is_not_ascii_is_refused_rather_than_fatal(
    client: AsyncClient,
    password: str,
) -> None:
    """A wrong password is a 403 whatever alphabet it is written in.

    `secrets.compare_digest` raises on strings that are not both ASCII instead of returning
    False, and a `TypeError` here is caught by nothing — so anyone could turn any admin
    request into a 500 by sending one accented character.

    Sent as bytes because that is what a header is: httpx, like the browser's own `Headers`,
    refuses to guess an encoding for a string that is not ASCII, so a client with such a
    password has to put its UTF-8 on the wire itself.
    """
    header = f"Bearer {password}".encode()

    response = await client.get("/api/v1/admin/audit", headers={b"Authorization": header})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DISPATCHER_FORBIDDEN"


def test_a_password_that_is_not_ascii_still_opens_the_door() -> None:
    """And the right one is accepted, so the alphabet costs nothing but the crash.

    The header arrives as bytes and reaches the comparison decoded as latin-1, one character
    per byte; a client sending a non-ASCII password sends it UTF-8 encoded. Spelling that
    round trip out here is the point of the test — it is the only reason the two sides meet.
    """
    as_starlette_decodes_it = CYRILLIC_PASSWORD.encode().decode("latin-1")

    assert password_matches(as_starlette_decodes_it, CYRILLIC_PASSWORD)
    assert not password_matches(as_starlette_decodes_it, "Автобус2025")


async def test_audit_records_full_trip_lifecycle(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    keep = await make_trip(seats=3)
    disposable = await make_trip(seats=3)

    await client.post(f"/api/v1/admin/trips/{keep['trip_id']}/cancel", headers=admin_headers)
    await client.request("DELETE", f"/api/v1/admin/trips/{disposable['trip_id']}", headers=admin_headers)

    entries = await _audit(client, admin_headers)
    assert _find(entries, "trip_created", keep["trip_id"]) is not None
    assert _find(entries, "trip_cancelled", keep["trip_id"]) is not None
    assert _find(entries, "trip_deleted", disposable["trip_id"]) is not None
    assert all(e["target_type"] == "trip" for e in entries if e["action"].startswith("trip_"))


async def test_audit_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/api/v1/admin/audit")
    assert response.status_code == 401


@pytest.mark.parametrize("wildcard", ["%", "_"])
async def test_a_wildcard_typed_into_a_dispatcher_search_finds_nothing(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    wildcard: str,
) -> None:
    """A search box is a search box, not a pattern language.

    Two of this project's searches built their LIKE pattern out of what was typed, so «%»
    asked for everything and «_» for anything — the dispatcher looking for a stop called «_»
    got the whole list back, and «Ялта_1» found «Ялта-1». The rule for turning a typed string
    into a pattern has lived in one place all along; these two did not go through it.
    """
    trip = await make_trip(seats=3)
    await book(trip["trip_id"], seats=1)

    bookings = await client.get("/api/v1/admin/bookings", params={"query": wildcard}, headers=admin_headers)
    trips = await client.get("/api/v1/admin/trips", params={"query": wildcard}, headers=admin_headers)

    assert bookings.json()["total"] == 0, "a wildcard is a character somebody typed, not «everything»"
    assert trips.json()["total"] == 0


async def test_a_stop_whose_name_holds_a_wildcard_is_found_by_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """And escaping it does not mean it stops being searchable — «Ялта_1» finds «Ялта_1»."""
    trip = await make_trip(seats=3, destination="Ялта_1")

    found = await client.get("/api/v1/admin/trips", params={"query": "Ялта_1"}, headers=admin_headers)

    assert [item["trip_id"] for item in found.json()["items"]] == [trip["trip_id"]]
