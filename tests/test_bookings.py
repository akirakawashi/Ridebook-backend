"""Passenger booking lifecycle: hold the seats, refuse to oversell, retry safely."""

import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient

from backend.application.bookings import service as bookings_service
from tests.conftest import BookFactory, ConfirmFactory, TripFactory

REFUSED_COMMIT = "the commit went nowhere"
PASSENGER = {"last_name": "Иванов", "first_name": "Иван", "middle_name": "Иванович"}


async def test_create_holds_the_seats_it_was_given(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=3)

    response = await book(trip["trip_id"], seats=2)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["payment_status"] == "pending"
    assert body["origin"] == "Москва"
    assert body["destination"] == "Казань"
    assert body["unit_price"] == "100.00"
    assert body["total_amount"] == "200.00"

    detail = await client.get(f"/api/v1/trips/{trip['trip_id']}")
    assert detail.json()["free_seats"] == 1


async def test_overbooking_rejected_sequentially(
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=2)

    assert (await book(trip["trip_id"], seats=2, phone="+79990000001")).status_code == 200
    overflow = await book(trip["trip_id"], seats=1, phone="+79990000002")
    assert overflow.status_code == 409
    assert overflow.json()["error"]["code"] == "BOOKING_NO_SEATS_AVAILABLE"


async def test_overbooking_protected_under_concurrency(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
) -> None:
    trip = await make_trip(seats=3)

    responses = await asyncio.gather(
        # A phone each: six people racing for three seats, not one person tapping six times.
        *(book(trip["trip_id"], seats=1, phone=f"+7999000100{index}") for index in range(6)),
    )
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 3
    assert statuses.count(409) == 3

    detail = await client.get(f"/api/v1/trips/{trip['trip_id']}")
    assert detail.json()["free_seats"] == 0


async def test_idempotency_key_prevents_duplicate_hold_and_rejects_reuse(
    client: AsyncClient,
    make_trip: TripFactory,
    book: BookFactory,
    confirm_phone: ConfirmFactory,
) -> None:
    trip = await make_trip(seats=3)
    key = str(uuid4())
    # One confirmed phone, presented twice — a client retrying its own request, which is the
    # only thing the idempotency key is there for.
    proof = await confirm_phone()

    first, retry = await asyncio.gather(
        book(trip["trip_id"], seats=1, verification_id=proof, idempotency_key=key),
        book(trip["trip_id"], seats=1, verification_id=proof, idempotency_key=key),
    )
    assert first.status_code == 200
    assert retry.status_code == 200
    assert first.json()["booking_id"] == retry.json()["booking_id"]
    assert (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()["free_seats"] == 2

    conflict = await book(trip["trip_id"], seats=2, idempotency_key=key)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "BOOKING_IDEMPOTENCY_CONFLICT"


async def test_a_booking_that_does_not_happen_hands_the_phone_proof_back(
    make_trip: TripFactory,
    book: BookFactory,
    confirm_phone: ConfirmFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proof spent on nothing has to come back, because Redis does not roll back.

    The phone proof is taken with `GETDEL` before the booking is written, which is what keeps
    two bookings from racing on one proof. PostgreSQL rolling the booking back does not put it
    back — so the passenger was left with no booking, no proof, and a send cooldown between
    them and a new code, for a booking they never got.
    """
    trip = await make_trip(seats=5)
    verification_id = await confirm_phone()

    async def fail_to_commit(*_args: object, **_kwargs: object) -> None:
        raise TimeoutError(REFUSED_COMMIT)

    monkeypatch.setattr(bookings_service, "commit_now", fail_to_commit)
    lost = await book(trip["trip_id"], verification_id=verification_id, customer=PASSENGER)
    monkeypatch.undo()

    # A commit that times out is the database being unreachable, and that is the answer the
    # passenger gets — the point is what it costs them, not what it is called.
    assert lost.status_code == 503

    retried = await book(trip["trip_id"], verification_id=verification_id, customer=PASSENGER)

    assert retried.status_code == 200, retried.json()
    assert retried.json()["booking_id"], "the proof was still good for the booking it was taken for"
