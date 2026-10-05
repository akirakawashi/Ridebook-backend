"""Passenger accounts: who a booking belongs to, and what it takes to make one."""

from uuid import uuid4

from httpx import AsyncClient, Response

from tests.conftest import PASSENGER_NAME, BookFactory, ConfirmFactory, TripFactory

PHONE = "+79995550001"
OTHER_NAME = {"last_name": "Другой", "first_name": "Другое", "middle_name": "Другович"}


async def _admin_bookings(client: AsyncClient, admin_headers: dict[str, str], **params: str) -> dict:
    """Return the dispatcher's booking listing."""
    response = await client.get("/api/v1/admin/bookings", params=params, headers=admin_headers)
    response.raise_for_status()
    return response.json()


async def test_booking_names_the_passenger_who_confirmed_the_phone(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """The dispatcher sees a person and a number where an email address used to be."""
    trip = await make_trip(seats=2)

    assert (await book(trip["trip_id"], phone=PHONE)).status_code == 200

    item = (await _admin_bookings(client, admin_headers))["items"][0]
    assert item["customer_name"] == "Пассажиров Пётр Петрович"
    assert item["customer_phone"] == "+7 999 555-00-01"
    assert item["customer_id"]


async def test_one_number_is_one_passenger_however_it_was_typed(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """Booking twice from one number adds a booking, not a second account.

    The two spellings are the same person, and if the account were keyed on what was typed,
    the passenger's own page would show them half their trips.
    """
    trip = await make_trip(seats=4)

    assert (await book(trip["trip_id"], phone="+7 999 555-00-02")).status_code == 200
    assert (await book(trip["trip_id"], phone="89995550002")).status_code == 200

    items = (await _admin_bookings(client, admin_headers))["items"]
    assert len(items) == 2
    assert len({item["customer_id"] for item in items}) == 1


async def test_a_later_booking_does_not_rename_the_passenger(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """An account keeps the name it was opened with — nobody is renamed behind their back."""
    trip = await make_trip(seats=4)
    await book(trip["trip_id"], phone=PHONE)

    await book(trip["trip_id"], phone=PHONE, customer=OTHER_NAME)

    names = {item["customer_name"] for item in (await _admin_bookings(client, admin_headers))["items"]}
    assert names == {"Пассажиров Пётр Петрович"}


async def test_booking_without_a_confirmed_phone_is_refused(
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """A proof nobody issued buys nothing: the phone is what a booking is made against."""
    trip = await make_trip(seats=2)

    response = await book(trip["trip_id"], verification_id=str(uuid4()))

    assert response.status_code == 410
    assert response.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


async def test_one_confirmation_buys_one_booking(
    make_trip: TripFactory,
    book: BookFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    """The proof is spent by the booking that used it, and the next one needs a new code."""
    trip = await make_trip(seats=4)
    proof = await confirm_phone(PHONE)

    assert (await book(trip["trip_id"], verification_id=proof)).status_code == 200
    second = await book(trip["trip_id"], verification_id=proof)

    assert second.status_code == 410
    assert second.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


async def test_a_refused_booking_keeps_the_confirmed_phone(
    make_trip: TripFactory,
    book: BookFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    """Picking a sold-out interval must not cost the passenger their confirmation.

    Otherwise a wrong choice means waiting out the resend pause before trying the next trip —
    punishment for a mistake the timetable made, not them.
    """
    sold_out = await make_trip(seats=1)
    free = await make_trip(seats=1)
    await book(sold_out["trip_id"], seats=1)
    proof = await confirm_phone(PHONE)

    refused = await book(sold_out["trip_id"], seats=1, verification_id=proof)
    assert refused.status_code == 409

    assert (await book(free["trip_id"], seats=1, verification_id=proof)).status_code == 200


async def test_a_passenger_without_a_patronymic_can_still_book(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    """It tells two Ivanovs apart on a boarding list, but not everybody has one to give.

    Asked for and not demanded, exactly as a driver's is. A contract that refused them would
    be a door those passengers could never walk through, and the name still reads correctly
    without it: the join drops the part that is not there rather than leaving a gap.
    """
    trip = await make_trip(seats=2)
    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    async def book_named(customer: dict) -> Response:
        return await client.post(
            "/api/v1/bookings",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "trip_id": trip["trip_id"],
                "from_stop_id": offer["from_stop_id"],
                "to_stop_id": offer["to_stop_id"],
                "verification_id": await confirm_phone(),
                "customer": customer,
                "seats_count": 1,
                "expected_unit_price": offer["price"],
                "expected_price_revision": offer["price_revision"],
            },
        )

    without_patronymic = {key: value for key, value in PASSENGER_NAME.items() if key != "middle_name"}
    accepted = await book_named(without_patronymic)
    assert accepted.status_code == 200

    # The name is assembled without the missing part rather than with a hole in the middle.
    listing = await _admin_bookings(client, admin_headers)
    assert [item["customer_name"] for item in listing["items"]] == ["Пассажиров Пётр"]

    # Surname and first name stay required: without them the manifest has nothing to print.
    refused = await book_named({**PASSENGER_NAME, "first_name": "   "})
    assert refused.status_code == 422


async def test_dispatcher_finds_a_booking_by_passenger_name_and_number(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    """Search folds a name and a number the same way the account stores them.

    A dispatcher taking a call types «8 999…» while the account holds «+7 999…», and types a
    surname in whatever case they please — both have to find the same booking.
    """
    trip = await make_trip(seats=4)
    wanted = await book(trip["trip_id"], phone="+79995550003", customer=OTHER_NAME)
    await book(trip["trip_id"], phone="+79995550004")
    booking_id = wanted.json()["booking_id"]

    by_name = await _admin_bookings(client, admin_headers, query="другой")
    by_trunk_prefix = await _admin_bookings(client, admin_headers, query="89995550003")
    by_tail = await _admin_bookings(client, admin_headers, query="5550003")

    assert [item["booking_id"] for item in by_name["items"]] == [booking_id]
    assert [item["booking_id"] for item in by_trunk_prefix["items"]] == [booking_id]
    assert [item["booking_id"] for item in by_tail["items"]] == [booking_id]
