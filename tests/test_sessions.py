"""Signing in, staying signed in, and what a session lets a passenger do."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http import HTTPStatus
from uuid import UUID, uuid4

from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.application.customers import CustomerService
from backend.application.customers.models import CustomerNameDTO
from backend.application.sessions.models import ClientContextDTO
from backend.application.sessions.service import CustomerSessionService
from backend.application.verification import VerificationService
from backend.config.session import SessionConfig
from backend.config.verification import VerificationConfig
from backend.infrastructure.database.engine import create_session_maker
from backend.infrastructure.database.repositories import CustomerSessionRepository
from backend.infrastructure.redis.cache import VerificationCacheService
from backend.infrastructure.sms.sms_service import ConsoleSmsService
from tests.conftest import (
    PASSENGER_NAME,
    BookFactory,
    ConfirmFactory,
    SignInFactory,
    TripFactory,
)

PHONE = "+79995551001"
OTHER_NAME = {"last_name": "Иванов", "first_name": "Иван", "middle_name": "Иванович"}
SIMULTANEOUS_SIGN_INS = 4


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _stored_deadline(engine: AsyncEngine) -> datetime:
    """Return the one session row's deadline, straight from the table."""
    async with engine.begin() as connection:
        return (await connection.execute(text("SELECT expires_at FROM customer_session"))).scalar_one()


async def _age_session(engine: AsyncEngine, *, days: int) -> None:
    """Pretend the session was last touched some days ago, by ageing its deadline."""
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE customer_session SET expires_at = expires_at - make_interval(days => :days)"),
            {"days": days},
        )


async def test_a_new_number_is_asked_for_a_name_and_keeps_its_proof(
    client: AsyncClient,
    confirm_phone: ConfirmFactory,
) -> None:
    """The first sign-in refuses, says why, and does not burn the code the passenger just typed."""
    verification_id = await confirm_phone(PHONE)

    refused = await client.post("/api/v1/sessions", json={"verification_id": verification_id})
    assert refused.status_code == HTTPStatus.NOT_FOUND
    assert refused.json()["error"]["code"] == "CUSTOMER_NOT_REGISTERED"

    # The same proof, because asking for a name must not cost a new SMS.
    opened = await client.post(
        "/api/v1/sessions",
        json={"verification_id": verification_id, "customer": PASSENGER_NAME},
    )
    assert opened.status_code == HTTPStatus.CREATED
    assert opened.json()["customer"]["phone"] == "+7 999 555-10-01"


async def test_a_known_number_signs_in_without_giving_a_name_again(
    client: AsyncClient,
    confirm_phone: ConfirmFactory,
    sign_in: SignInFactory,
) -> None:
    """Registration happens once; every visit after it is just a code."""
    await sign_in(PHONE)

    verification_id = await confirm_phone(PHONE)
    opened = await client.post("/api/v1/sessions", json={"verification_id": verification_id})

    assert opened.status_code == HTTPStatus.CREATED
    assert opened.json()["customer"]["full_name"] == "Пассажиров Пётр Петрович"


async def test_a_proof_signs_in_only_once(client: AsyncClient, confirm_phone: ConfirmFactory) -> None:
    """The proof is spent by the sign-in that used it, so replaying it is refused."""
    verification_id = await confirm_phone(PHONE)
    body = {"verification_id": verification_id, "customer": PASSENGER_NAME}

    assert (await client.post("/api/v1/sessions", json=body)).status_code == HTTPStatus.CREATED
    replayed = await client.post("/api/v1/sessions", json=body)

    assert replayed.status_code == HTTPStatus.GONE
    assert replayed.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


async def test_one_proof_opens_exactly_one_session_under_concurrency(
    client: AsyncClient,
    confirm_phone: ConfirmFactory,
    sign_in: SignInFactory,
    db_engine: AsyncEngine,
) -> None:
    """Two tabs submitting the same confirmation at once must not both walk away signed in.

    The store reads and deletes the proof in one command, so exactly one caller can be the one
    that removed it — that is what decides the winner, not the order the requests arrived in.
    """
    await sign_in(PHONE)
    verification_id = await confirm_phone(PHONE)

    attempts = [
        client.post("/api/v1/sessions", json={"verification_id": verification_id})
        for _ in range(SIMULTANEOUS_SIGN_INS)
    ]
    responses = await asyncio.gather(*attempts)

    opened = [response for response in responses if response.status_code == HTTPStatus.CREATED]
    refused = [response for response in responses if response.status_code == HTTPStatus.GONE]
    assert len(opened) == 1, "one confirmed code must buy one session"
    assert len(refused) == SIMULTANEOUS_SIGN_INS - 1

    # The first sign-in of the test left a session too, so the winner is the only one added.
    async with db_engine.begin() as connection:
        assert (await connection.execute(text("SELECT count(*) FROM customer_session"))).scalar_one() == 2


async def test_me_answers_the_signed_in_passenger_and_refuses_everyone_else(
    client: AsyncClient,
    sign_in: SignInFactory,
) -> None:
    """One error covers no token, a made-up token and a signed-out one."""
    token = await sign_in(PHONE)

    mine = await client.get("/api/v1/me", headers=_bearer(token))
    assert mine.status_code == HTTPStatus.OK
    assert mine.json()["phone"] == "+7 999 555-10-01"

    assert (await client.get("/api/v1/me")).status_code == HTTPStatus.UNAUTHORIZED
    invented = await client.get("/api/v1/me", headers=_bearer("not-a-real-token"))
    assert invented.status_code == HTTPStatus.UNAUTHORIZED
    assert invented.json()["error"]["code"] == "CUSTOMER_UNAUTHORIZED"


async def test_signing_out_kills_this_device_only(
    client: AsyncClient,
    sign_in: SignInFactory,
) -> None:
    """The other browser stays signed in, which is what makes «sign out everywhere» a button of its own."""
    laptop = await sign_in(PHONE)
    phone_token = await sign_in(PHONE)

    assert (
        await client.delete("/api/v1/sessions", headers=_bearer(laptop))
    ).status_code == HTTPStatus.NO_CONTENT

    assert (await client.get("/api/v1/me", headers=_bearer(laptop))).status_code == HTTPStatus.UNAUTHORIZED
    assert (await client.get("/api/v1/me", headers=_bearer(phone_token))).status_code == HTTPStatus.OK


async def test_signing_out_everywhere_kills_every_device(
    client: AsyncClient,
    sign_in: SignInFactory,
) -> None:
    """Including the one that asked: that is the point of the button."""
    laptop = await sign_in(PHONE)
    phone_token = await sign_in(PHONE)

    closed = await client.delete("/api/v1/sessions/all", headers=_bearer(laptop))
    assert closed.status_code == HTTPStatus.NO_CONTENT

    assert (await client.get("/api/v1/me", headers=_bearer(laptop))).status_code == HTTPStatus.UNAUTHORIZED
    assert (
        await client.get("/api/v1/me", headers=_bearer(phone_token))
    ).status_code == HTTPStatus.UNAUTHORIZED


async def test_an_expired_session_is_not_accepted(
    client: AsyncClient,
    sign_in: SignInFactory,
    db_engine: AsyncEngine,
) -> None:
    """Thirty days without a visit and the token is a string again."""
    token = await sign_in(PHONE)
    await _age_session(db_engine, days=31)

    assert (await client.get("/api/v1/me", headers=_bearer(token))).status_code == HTTPStatus.UNAUTHORIZED


async def test_a_visit_pushes_the_deadline_only_once_a_day(
    client: AsyncClient,
    sign_in: SignInFactory,
    db_engine: AsyncEngine,
) -> None:
    """Sliding expiry that costs one UPDATE a day rather than one per request."""
    token = await sign_in(PHONE)
    issued = await _stored_deadline(db_engine)

    (await client.get("/api/v1/me", headers=_bearer(token))).raise_for_status()
    assert await _stored_deadline(db_engine) == issued, "a second request must not rewrite the row"

    await _age_session(db_engine, days=2)
    aged = await _stored_deadline(db_engine)
    (await client.get("/api/v1/me", headers=_bearer(token))).raise_for_status()
    renewed = await _stored_deadline(db_engine)

    assert renewed > aged
    assert renewed > datetime.now(UTC) + timedelta(days=29)


async def test_signing_in_clears_this_passengers_expired_rows(
    sign_in: SignInFactory,
    db_engine: AsyncEngine,
) -> None:
    """Dead sessions are swept when their owner comes back, not by a job that has to exist."""
    await sign_in(PHONE)
    await _age_session(db_engine, days=31)

    await sign_in(PHONE)

    async with db_engine.begin() as connection:
        remaining = (await connection.execute(text("SELECT count(*) FROM customer_session"))).scalar_one()
    assert remaining == 1


async def test_a_session_books_without_a_second_code(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """Being signed in already proves the number answered a code — once is enough."""
    trip = await make_trip(seats=2)
    token = await sign_in(PHONE)

    created = await book(trip["trip_id"], token=token)
    assert created.status_code == HTTPStatus.OK

    listing = await client.get("/api/v1/admin/bookings", headers=admin_headers)
    item = listing.json()["items"][0]
    assert item["customer_phone"] == "+7 999 555-10-01"
    assert item["customer_name"] == "Пассажиров Пётр Петрович"


async def test_a_booking_may_not_carry_both_a_session_and_a_code(
    client: AsyncClient,
    make_trip: TripFactory,
    confirm_phone: ConfirmFactory,
    sign_in: SignInFactory,
) -> None:
    """Whose booking it is has to be said once.

    Preferring one silently would file a seat bought for a friend on my laptop under my own
    account, and the friend would find out when their trip is missing from their page.
    """
    trip = await make_trip(seats=2)
    token = await sign_in(PHONE)
    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    ambiguous = await client.post(
        "/api/v1/bookings",
        headers={"Idempotency-Key": str(uuid4()), **_bearer(token)},
        json={
            "trip_id": trip["trip_id"],
            "from_stop_id": offer["stops"][0]["trip_stop_id"],
            "to_stop_id": offer["stops"][-1]["trip_stop_id"],
            "verification_id": await confirm_phone("+79995551002"),
            "customer": OTHER_NAME,
            "seats_count": 1,
            "expected_unit_price": offer["price"],
            "expected_price_revision": offer["price_revision"],
        },
    )

    assert ambiguous.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert ambiguous.json()["error"]["code"] == "BOOKING_IDENTITY_AMBIGUOUS"


async def test_a_booking_with_no_identity_at_all_is_refused(
    client: AsyncClient,
    make_trip: TripFactory,
) -> None:
    """Neither signed in nor holding a confirmed phone: there is nobody to sell a seat to."""
    trip = await make_trip(seats=2)
    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    anonymous = await client.post(
        "/api/v1/bookings",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "trip_id": trip["trip_id"],
            "from_stop_id": offer["stops"][0]["trip_stop_id"],
            "to_stop_id": offer["stops"][-1]["trip_stop_id"],
            "seats_count": 1,
            "expected_unit_price": offer["price"],
            "expected_price_revision": offer["price_revision"],
        },
    )

    assert anonymous.status_code == HTTPStatus.UNAUTHORIZED
    assert anonymous.json()["error"]["code"] == "CUSTOMER_UNAUTHORIZED"


async def test_a_dead_session_is_refused_rather_than_served_as_a_stranger(
    client: AsyncClient,
    make_trip: TripFactory,
    sign_in: SignInFactory,
) -> None:
    """A passenger who believes they are signed in must not have a booking filed under nobody."""
    trip = await make_trip(seats=2)
    token = await sign_in(PHONE)
    (await client.delete("/api/v1/sessions", headers=_bearer(token))).raise_for_status()
    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    refused = await client.post(
        "/api/v1/bookings",
        headers={"Idempotency-Key": str(uuid4()), **_bearer(token)},
        json={
            "trip_id": trip["trip_id"],
            "from_stop_id": offer["stops"][0]["trip_stop_id"],
            "to_stop_id": offer["stops"][-1]["trip_stop_id"],
            "seats_count": 1,
            "expected_unit_price": offer["price"],
            "expected_price_revision": offer["price_revision"],
        },
    )

    assert refused.status_code == HTTPStatus.UNAUTHORIZED
    assert refused.json()["error"]["code"] == "CUSTOMER_UNAUTHORIZED"


async def test_the_dispatcher_password_is_not_a_passenger_session(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """One header carries two different credentials, and neither is accepted in the other's place."""
    assert (await client.get("/api/v1/me", headers=admin_headers)).status_code == HTTPStatus.UNAUTHORIZED


async def test_signing_out_without_a_session_is_refused(client: AsyncClient) -> None:
    """There is nothing to close, and answering «done» would say otherwise."""
    assert (await client.delete("/api/v1/sessions")).status_code == HTTPStatus.UNAUTHORIZED


async def test_my_page_shows_my_bookings_and_nobody_elses(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """Two passengers on one trip see one booking each."""
    trip = await make_trip(seats=4)
    mine = await sign_in(PHONE)
    (await book(trip["trip_id"], token=mine)).raise_for_status()
    (await book(trip["trip_id"], phone="+79995551003", customer=OTHER_NAME)).raise_for_status()

    page = await client.get("/api/v1/me/bookings", headers=_bearer(mine))

    assert page.status_code == HTTPStatus.OK
    body = page.json()
    assert body["total"] == 1
    assert body["items"][0]["customer_phone"] == "+7 999 555-10-01"


async def test_my_page_puts_the_next_trip_first(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """The page answers «which trip am I about to take», so buying order does not set the order.

    And a booking that is over — here, cancelled — leaves the top for the ones still ahead.
    """
    far = await make_trip(seats=4, departure_at="2030-09-20T10:00:00Z")
    near = await make_trip(seats=4, departure_at="2030-09-01T10:00:00Z")
    token = await sign_in(PHONE)
    (await book(far["trip_id"], token=token)).raise_for_status()
    (await book(near["trip_id"], token=token)).raise_for_status()

    items = (await client.get("/api/v1/me/bookings", headers=_bearer(token))).json()["items"]
    assert [item["trip_id"] for item in items] == [near["trip_id"], far["trip_id"]]

    cancelled = await client.post(
        f"/api/v1/me/bookings/{items[0]['booking_id']}/cancel",
        headers=_bearer(token),
    )
    assert cancelled.status_code == HTTPStatus.NO_CONTENT

    reordered = (await client.get("/api/v1/me/bookings", headers=_bearer(token))).json()["items"]
    assert [item["trip_id"] for item in reordered] == [far["trip_id"], near["trip_id"]]


async def test_my_booking_names_the_bus_and_the_driver_that_will_come(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """The boarding pass answers «who am I looking for» on its own.

    Not by asking the trip offer for it: the offer stops answering the moment the bus leaves,
    and that is exactly when the passenger is standing at the roadside holding the phone.

    The crew is read at every request, never copied onto the booking, so the passenger is
    shown the number that is current — the same rule the trip page follows.
    """
    trip = await make_trip(seats=4)
    token = await sign_in(PHONE)
    (await book(trip["trip_id"], token=token)).raise_for_status()

    booking = (await client.get("/api/v1/me/bookings", headers=_bearer(token))).json()["items"][0]

    assert booking["vehicle"]["plate"] == trip["vehicle"]["plate"]
    assert booking["driver"]["full_name"] == trip["driver"]["full_name"]

    await client.put(
        f"/api/v1/admin/drivers/{trip['driver']['driver_id']}",
        json={
            "definition": {
                "last_name": "Подменный",
                "first_name": "Водитель",
                "phone": "+7 900 000-11-22",
                "photo": None,
                "is_public": False,
            },
        },
        headers=admin_headers,
    )

    reread = (await client.get("/api/v1/me/bookings", headers=_bearer(token))).json()["items"][0]
    assert reread["driver"]["phone"] == "+7 900 000-11-22"


async def test_a_passenger_cancels_their_own_booking(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """And the journal says it was the passenger, not the dispatcher."""
    trip = await make_trip(seats=2)
    token = await sign_in(PHONE)
    booking_id = (await book(trip["trip_id"], token=token)).json()["booking_id"]

    cancelled = await client.post(f"/api/v1/me/bookings/{booking_id}/cancel", headers=_bearer(token))
    assert cancelled.status_code == HTTPStatus.NO_CONTENT

    page = await client.get("/api/v1/me/bookings", headers=_bearer(token))
    assert page.json()["items"][0]["status"] == "cancelled"

    journal = await client.get("/api/v1/admin/audit", params={"target": booking_id}, headers=admin_headers)
    entry = journal.json()["items"][0]
    assert entry["action"] == "booking_cancelled"
    assert entry["actor"] == "customer"


async def test_someone_elses_booking_is_simply_not_found(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
    sign_in: SignInFactory,
) -> None:
    """Not «forbidden»: that would confirm the booking exists to whoever is guessing ids."""
    trip = await make_trip(seats=4)
    stranger_booking = (await book(trip["trip_id"], phone="+79995551004", customer=OTHER_NAME)).json()
    token = await sign_in(PHONE)

    refused = await client.post(
        f"/api/v1/me/bookings/{stranger_booking['booking_id']}/cancel",
        headers=_bearer(token),
    )

    assert refused.status_code == HTTPStatus.NOT_FOUND
    assert refused.json()["error"]["code"] == "BOOKING_NOT_FOUND"


async def test_the_session_records_the_device_it_was_opened_from(
    client: AsyncClient,
    confirm_phone: ConfirmFactory,
    db_engine: AsyncEngine,
) -> None:
    """Stored for the owner to recognise later, and read from the hop we actually trust."""
    verification_id = await confirm_phone(PHONE)

    opened = await client.post(
        "/api/v1/sessions",
        json={"verification_id": verification_id, "customer": PASSENGER_NAME},
        headers={
            "User-Agent": "Mozilla/5.0 (iPhone)",
            # Everything left of the last entry was written by the caller and may be a lie.
            "X-Forwarded-For": "203.0.113.9, 198.51.100.7",
        },
    )
    opened.raise_for_status()

    async with db_engine.begin() as connection:
        row = (await connection.execute(text("SELECT user_agent, ip_address FROM customer_session"))).one()
    assert row.user_agent == "Mozilla/5.0 (iPhone)"
    assert row.ip_address == "198.51.100.7"


async def test_a_token_is_only_handed_out_once_the_session_is_durable(
    db_engine: AsyncEngine,
    redis_client: Redis,
    confirm_phone: ConfirmFactory,
) -> None:
    """Signing in is the case the explicit commit exists for.

    A request's own commit runs after its response has gone out — dishka closes the container
    around the whole app — so a commit that fails there can be told to nobody. The passenger
    would be holding a token for a session never written, and the proof they spent to get it
    is already gone from Redis, which does not roll back with PostgreSQL. So the token is only
    returned once the row behind it is committed, which is what another connection seeing it
    means here.
    """
    verification_id = await confirm_phone()
    verification_config = VerificationConfig()
    # Built the way the application builds them — `expire_on_commit=False` is part of what
    # makes committing mid-use-case safe, so a session made any other way proves nothing.
    session_maker = create_session_maker(db_engine)

    async with session_maker() as request_session:
        service = CustomerSessionService(
            request_session,
            CustomerService(request_session),
            VerificationService(
                VerificationCacheService(redis_client, verification_config),
                ConsoleSmsService(),
                verification_config,
            ),
            SessionConfig(),
        )
        opened = await service.open(
            UUID(verification_id),
            CustomerNameDTO(last_name="Иванов", first_name="Иван", middle_name="Иванович"),
            ClientContextDTO(user_agent=None, ip_address=None),
        )

        # Still inside the request, with `request_session` alive: another connection can only
        # see this row if the work behind the token has already been committed.
        async with session_maker() as onlooker:
            found = await CustomerSessionRepository.get_active_with_customer(
                onlooker,
                sha256(opened.token.encode()).hexdigest(),
                now=datetime.now(UTC),
            )

    assert found is not None, "the token was handed out before the session it names existed"
