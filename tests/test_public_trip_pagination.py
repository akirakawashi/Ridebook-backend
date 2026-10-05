"""Public trip feed pagination, filtering, and concurrent-change scenarios."""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.application.errors import TripNotFoundError
from backend.application.trips.service import TripService
from backend.application.types.constants import SEARCH_QUERY_MAX_LENGTH
from backend.config.booking import BookingConfig
from backend.infrastructure.database.engine import create_session_maker
from tests.conftest import BookFactory, TripFactory

COMPACT_ITEM_FIELDS = {
    "trip_id",
    "from_stop_id",
    "to_stop_id",
    "origin",
    "destination",
    "departure_at",
    "arrival_at",
    "price",
    "currency",
    "free_seats",
    "intermediate_stops",
    "vehicle",
}


async def test_time_cursor_returns_stable_non_overlapping_pages(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    created = [await make_trip(departure_at=f"2030-09-01T{hour:02d}:00:00Z") for hour in (10, 11, 12)]

    first_response = await client.get("/api/v1/trips", params={"limit": 2})
    assert first_response.status_code == 200
    first = first_response.json()
    assert [item["trip_id"] for item in first["items"]] == [trip["trip_id"] for trip in created[:2]]
    assert first["has_more"] is True
    assert first["next_cursor"]
    assert set(first["items"][0]) == COMPACT_ITEM_FIELDS

    second_response = await client.get(
        "/api/v1/trips",
        params={"limit": 2, "cursor": first["next_cursor"]},
    )
    assert second_response.status_code == 200
    second = second_response.json()
    assert [item["trip_id"] for item in second["items"]] == [created[2]["trip_id"]]
    assert second["has_more"] is False
    assert second["next_cursor"] is None
    assert not ({item["trip_id"] for item in first["items"]} & {item["trip_id"] for item in second["items"]})


async def test_price_cursor_uses_departure_and_id_as_deterministic_ties(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    expensive = await make_trip(price="300.00", departure_at="2030-09-01T10:00:00Z")
    later_cheap = await make_trip(price="100.00", departure_at="2030-09-01T12:00:00Z")
    earlier_cheap = await make_trip(price="100.00", departure_at="2030-09-01T11:00:00Z")

    first = (await client.get("/api/v1/trips", params={"limit": 2, "sort": "price"})).json()
    assert [item["trip_id"] for item in first["items"]] == [
        earlier_cheap["trip_id"],
        later_cheap["trip_id"],
    ]
    assert first["has_more"] is True

    second = (
        await client.get(
            "/api/v1/trips",
            params={"limit": 2, "sort": "price", "cursor": first["next_cursor"]},
        )
    ).json()
    assert [item["trip_id"] for item in second["items"]] == [expensive["trip_id"]]
    assert second["has_more"] is False


async def test_cursor_is_rejected_when_invalid_or_reused_with_other_filters(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    await make_trip(departure_at="2030-09-01T10:00:00Z")
    await make_trip(departure_at="2030-09-01T11:00:00Z")
    first = (await client.get("/api/v1/trips", params={"limit": 1})).json()

    invalid = await client.get("/api/v1/trips", params={"cursor": "not-a-valid-cursor"})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "TRIP_VALIDATION"

    changed_filter = await client.get(
        "/api/v1/trips",
        params={"cursor": first["next_cursor"], "destination": "Другая"},
    )
    assert changed_filter.status_code == 422
    assert changed_filter.json()["error"]["code"] == "TRIP_VALIDATION"

    changed_sort = await client.get(
        "/api/v1/trips",
        params={"cursor": first["next_cursor"], "sort": "price"},
    )
    assert changed_sort.status_code == 422


async def test_date_is_applied_to_selected_boarding_stop_in_moscow_time(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    stops = [
        {
            "name": "A",
            "arrival_at": None,
            "departure_at": "2030-09-01T20:30:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "B",
            "arrival_at": "2030-09-01T21:20:00Z",
            "departure_at": "2030-09-01T21:30:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "C",
            "arrival_at": "2030-09-01T22:30:00Z",
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]
    prices = [
        {"from_position": 0, "to_position": 1, "amount": "40.00"},
        {"from_position": 0, "to_position": 2, "amount": "90.00"},
        {"from_position": 1, "to_position": 2, "amount": "70.00"},
    ]
    trip = await make_trip(stops=stops, prices=prices)

    local_second_day = await client.get(
        "/api/v1/trips",
        params={"origin": "b", "destination": "c", "date": "2030-09-02"},
    )
    assert [item["trip_id"] for item in local_second_day.json()["items"]] == [trip["trip_id"]]

    local_first_day = await client.get(
        "/api/v1/trips",
        params={"origin": "B", "destination": "C", "date": "2030-09-01"},
    )
    assert local_first_day.json()["items"] == []


async def test_capacity_is_filtered_only_on_the_selected_interval(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    stops = [
        {
            "name": "A",
            "arrival_at": None,
            "departure_at": "2030-09-01T10:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "B",
            "arrival_at": "2030-09-01T11:00:00Z",
            "departure_at": "2030-09-01T11:10:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "C",
            "arrival_at": "2030-09-01T12:00:00Z",
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]
    prices = [
        {"from_position": 0, "to_position": 1, "amount": "40.00"},
        {"from_position": 0, "to_position": 2, "amount": "90.00"},
        {"from_position": 1, "to_position": 2, "amount": "70.00"},
    ]
    trip = await make_trip(seats=1, stops=stops, prices=prices)
    booked = await book(trip["trip_id"], from_position=0, to_position=1)
    assert booked.status_code == 200

    full_interval = await client.get("/api/v1/trips", params={"origin": "A", "destination": "B"})
    assert full_interval.json()["items"] == []

    free_interval = await client.get("/api/v1/trips", params={"origin": "B", "destination": "C"})
    [offer] = free_interval.json()["items"]
    assert offer["trip_id"] == trip["trip_id"]
    assert offer["free_seats"] == 1


async def test_trip_that_becomes_full_between_pages_is_skipped_and_page_is_filled(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trips = [
        await make_trip(seats=1, departure_at=f"2030-09-01T{hour:02d}:00:00Z") for hour in (10, 11, 12, 13)
    ]
    first = (await client.get("/api/v1/trips", params={"limit": 2})).json()
    assert [item["trip_id"] for item in first["items"]] == [trip["trip_id"] for trip in trips[:2]]

    booked = await book(trips[2]["trip_id"], seats=1)
    assert booked.status_code == 200

    second = (
        await client.get(
            "/api/v1/trips",
            params={"limit": 2, "cursor": first["next_cursor"]},
        )
    ).json()
    assert [item["trip_id"] for item in second["items"]] == [trips[3]["trip_id"]]
    assert second["has_more"] is False


async def test_unseen_trip_uses_current_capacity_when_next_page_is_opened(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trips = [
        await make_trip(seats=3, departure_at=f"2030-09-01T{hour:02d}:00:00Z") for hour in (10, 11, 12, 13)
    ]
    first = (await client.get("/api/v1/trips", params={"limit": 2})).json()

    booked = await book(trips[2]["trip_id"], seats=1)
    assert booked.status_code == 200

    second = (
        await client.get(
            "/api/v1/trips",
            params={"limit": 2, "cursor": first["next_cursor"]},
        )
    ).json()
    assert [item["trip_id"] for item in second["items"]] == [trip["trip_id"] for trip in trips[2:]]
    assert [item["free_seats"] for item in second["items"]] == [2, 3]


async def test_cancelled_unseen_trip_is_skipped_between_pages(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    trips = [await make_trip(departure_at=f"2030-09-01T{hour:02d}:00:00Z") for hour in (10, 11, 12, 13)]
    first = (await client.get("/api/v1/trips", params={"limit": 2})).json()

    cancelled = await client.post(
        f"/api/v1/admin/trips/{trips[2]['trip_id']}/cancel",
        headers=admin_headers,
    )
    assert cancelled.status_code == 200

    second = (
        await client.get(
            "/api/v1/trips",
            params={"limit": 2, "cursor": first["next_cursor"]},
        )
    ).json()
    assert [item["trip_id"] for item in second["items"]] == [trips[3]["trip_id"]]


async def test_new_trip_before_cursor_appears_on_refresh_not_on_later_page(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    first_trip = await make_trip(departure_at="2030-09-01T10:00:00Z")
    second_trip = await make_trip(departure_at="2030-09-01T11:00:00Z")
    third_trip = await make_trip(departure_at="2030-09-01T12:00:00Z")
    first_page = (await client.get("/api/v1/trips", params={"limit": 2})).json()

    inserted = await make_trip(departure_at="2030-09-01T10:30:00Z")
    later_page = (
        await client.get(
            "/api/v1/trips",
            params={"limit": 2, "cursor": first_page["next_cursor"]},
        )
    ).json()
    assert [item["trip_id"] for item in later_page["items"]] == [third_trip["trip_id"]]

    refreshed = (await client.get("/api/v1/trips", params={"limit": 2})).json()
    assert [item["trip_id"] for item in refreshed["items"]] == [
        first_trip["trip_id"],
        inserted["trip_id"],
    ]
    assert second_trip["trip_id"] not in {item["trip_id"] for item in refreshed["items"]}


async def test_public_feed_rejects_page_larger_than_maximum(client: AsyncClient) -> None:
    response = await client.get("/api/v1/trips", params={"limit": 51})

    assert response.status_code == 422


async def test_a_city_that_only_lets_people_off_does_not_hide_the_stop_that_boards(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    """A city can appear twice in one run, and only one of the two may be boarded.

    The search picks the first stop of the named city and then requires boarding there. When
    the first one is technical — an airport the bus only drops at — the two conditions can
    never both hold, and the whole trip vanishes from the results even though the later stop
    in the same city is boardable and the pair is priced. The passenger is simply not shown a
    run the service is ready to sell them. Mirrored at the far end: the first stop of the
    destination city may be one the bus passes without letting anyone off.
    """
    stops = [
        {
            "name": "Керчь",
            "arrival_at": None,
            "departure_at": "2030-09-01T06:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "Симферополь (Аэропорт)",
            "arrival_at": "2030-09-01T08:00:00Z",
            "departure_at": "2030-09-01T08:10:00Z",
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
        {
            "name": "Симферополь (Автовокзал)",
            "arrival_at": "2030-09-01T08:40:00Z",
            "departure_at": "2030-09-01T09:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "Ялта (Объезд)",
            "arrival_at": "2030-09-01T10:00:00Z",
            "departure_at": "2030-09-01T10:05:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "Ялта (Автовокзал)",
            "arrival_at": "2030-09-01T10:40:00Z",
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]
    prices = [
        {"from_position": from_position, "to_position": to_position, "amount": "100.00"}
        for from_position, to_position in ((0, 1), (0, 2), (0, 4), (2, 4), (3, 4))
    ]
    trip = await make_trip(stops=stops, prices=prices)

    found = await client.get("/api/v1/trips", params={"origin": "Симферополь", "destination": "Ялта"})

    assert found.status_code == 200
    items = found.json()["items"]
    assert [item["trip_id"] for item in items] == [trip["trip_id"]]
    assert items[0]["origin"] == "Симферополь (Автовокзал)", "boarding is only offered where it is allowed"
    assert items[0]["destination"] == "Ялта (Автовокзал)", "and so is getting off"


async def test_a_city_the_bus_is_halfway_through_is_offered_from_the_stop_still_ahead(
    client: AsyncClient,
    db_engine: AsyncEngine,
    make_trip: TripFactory,
) -> None:
    """The same trap as the flag above, sprung by the clock instead.

    Boarding is refused at a stop the bus has already left, and that refusal used to live
    only outside the «which stop of this city» subquery. So a run halfway through a city with
    two boarding points — airport passed, coach station still ahead — had the subquery choose
    the airport and the outer query then refuse it, and the trip left the results altogether.
    Every condition a boarding stop has to meet is now asked of the candidates too.
    """
    trip = await make_trip(stops=_two_stops_in_one_city(), prices=_all_pairs_priced(4))
    stops = trip["stops"]
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE trip_stop SET arrival_at = NULL, departure_at = now() - interval '3 hours' "
                "WHERE trip_stop_id = :id"
            ),
            {"id": UUID(stops[0]["trip_stop_id"])},
        )
        await connection.execute(
            text(
                "UPDATE trip_stop SET arrival_at = now() - interval '90 minutes', "
                "departure_at = now() - interval '1 hour' WHERE trip_stop_id = :id"
            ),
            {"id": UUID(stops[1]["trip_stop_id"])},
        )

    found = await client.get("/api/v1/trips", params={"origin": "Симферополь", "destination": "Ялта"})

    items = found.json()["items"]
    assert [item["trip_id"] for item in items] == [trip["trip_id"]]
    assert items[0]["origin"] == "Симферополь (Автовокзал)", "the one the bus has not reached yet"


def _two_stops_in_one_city() -> list[dict]:
    """Four stops, the middle two in one city: its airport and its coach station."""
    return [
        {
            "name": "Керчь",
            "arrival_at": None,
            "departure_at": "2030-09-01T06:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": False,
        },
        {
            "name": "Симферополь (Аэропорт)",
            "arrival_at": "2030-09-01T08:00:00Z",
            "departure_at": "2030-09-01T08:10:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "Симферополь (Автовокзал)",
            "arrival_at": "2030-09-01T08:40:00Z",
            "departure_at": "2030-09-01T09:00:00Z",
            "pickup_allowed": True,
            "dropoff_allowed": True,
        },
        {
            "name": "Ялта",
            "arrival_at": "2030-09-01T10:40:00Z",
            "departure_at": None,
            "pickup_allowed": False,
            "dropoff_allowed": True,
        },
    ]


def _all_pairs_priced(stop_count: int) -> list[dict]:
    """Price every forward pair, so nothing is missing from the matrix for its own reasons."""
    return [
        {"from_position": from_position, "to_position": to_position, "amount": "100.00"}
        for from_position in range(stop_count)
        for to_position in range(from_position + 1, stop_count)
    ]


async def test_the_public_feed_refuses_a_query_longer_than_any_name_it_could_match(
    client: AsyncClient,
) -> None:
    """The bound was written for this and applied everywhere except the one open door.

    `SEARCH_QUERY_MAX_LENGTH` says why in the constant itself: nothing worth finding is longer
    than the longest name it could match, and an unbounded query is a free way to make the
    database work. Every dispatcher search carries it — and those are behind a password. This
    one is not behind anything.
    """
    too_long = "я" * (SEARCH_QUERY_MAX_LENGTH + 1)

    refused = await client.get("/api/v1/trips", params={"origin": too_long})

    assert refused.status_code == 422
    assert refused.json()["error"]["message"].startswith("origin:")


CUTOFF_MINUTES = 30


async def test_the_feed_and_the_card_close_selling_when_the_booking_does(
    db_engine: AsyncEngine,
    make_trip: TripFactory,
) -> None:
    """One deadline, asked in three places and until now spelled three ways.

    Selling closes `BOOKING_SALES_CUTOFF_MINUTES` before boarding, and only the booking knew
    it: the feed filtered on «has not departed yet», and so did the trip card. At the default
    of zero all three agree, which is why nothing ever caught it; at any other value they
    differ by exactly the cutoff, and a passenger searches, opens a card with free seats,
    fills in the form and is refused at the last step.
    """
    trip = await make_trip(seats=5)
    trip_id = UUID(trip["trip_id"])
    session_maker = create_session_maker(db_engine)
    # Still ahead, but not by enough to be sold under a thirty-minute cutoff.
    await _move_departure_within(db_engine, trip_id, minutes=CUTOFF_MINUTES - 10)

    async with session_maker() as session:
        closing = TripService(session, BookingConfig(sales_cutoff_minutes=CUTOFF_MINUTES))
        selling = TripService(session, BookingConfig(sales_cutoff_minutes=0))

        page = await closing.list_available(limit=20)
        with pytest.raises(TripNotFoundError):
            await closing.get_available(trip_id)

        # The same run, the same moment, no cutoff: on sale, and that is the control.
        still_on_sale = await selling.list_available(limit=20)

    assert [item.trip_id for item in page.items] == []
    assert [item.trip_id for item in still_on_sale.items] == [trip_id]


async def _move_departure_within(engine: AsyncEngine, trip_id: UUID, *, minutes: int) -> None:
    """Bring the whole run forward so it leaves in `minutes`, keeping every gap it had."""
    async with engine.begin() as connection:
        await connection.execute(
            text(
                """
                UPDATE trip_stop AS moved
                SET arrival_at = moved.arrival_at - shift.by,
                    departure_at = moved.departure_at - shift.by
                FROM (
                    SELECT min(departure_at) - (now() + make_interval(mins => :minutes)) AS by
                    FROM trip_stop WHERE trip_id = :trip_id
                ) AS shift
                WHERE moved.trip_id = :trip_id
                """
            ),
            {"trip_id": trip_id, "minutes": minutes},
        )
