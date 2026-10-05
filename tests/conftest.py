"""Integration-test harness: real Postgres (testcontainers) + in-process ASGI app.

The app is driven over ``httpx.ASGITransport`` (no uvicorn) against a throwaway
Postgres container. Its real lifespan runs, so DI warm-up and the asyncpg engine
are exercised exactly as in production. Each test starts from truncated tables.
"""

import asyncio
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from http import HTTPStatus
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import Engine, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from testcontainers.community.minio import MinioContainer
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from backend.application.trips.naming import split_stop_name
from backend.application.types.constants import SEATS_MAX_COUNT
from backend.application.types.phones import normalize_phone
from backend.infrastructure.redis.cache.verification_cache_service import (
    COOLDOWN_CACHE,
    HOURLY_CACHE,
    PHONE_TEMPLATE,
)

POSTGRES_IMAGE = "postgres:18.1-trixie"
REDIS_IMAGE = "redis:8.4.0"
MINIO_IMAGE = "pgsty/minio:RELEASE.2026-06-18T00-00-00Z"
MINIO_ACCESS_KEY = "minioadmin"
MINIO_SECRET_KEY = "minioadmin"
MEDIA_BUCKET = "ridebook-media-test"
MEDIA_MAX_UPLOAD_BYTES = 4096
ADMIN_PASSWORD = "test-secret"
PASSENGER_NAME = {"last_name": "Пассажиров", "first_name": "Пётр", "middle_name": "Петрович"}
_passenger_numbers = count(1)
_CODE_FOR_PHONE = "to={phone} code=(\\d+)"
FUTURE_DEPARTURE = "2030-09-01T10:00:00Z"
FUTURE_ARRIVAL = "2030-09-01T12:00:00Z"
PROJECT_ROOT = Path(__file__).resolve().parents[1]

TripFactory = Callable[..., Awaitable[dict]]
StandInFactory = Callable[[], Awaitable[tuple[str, str]]]


@contextmanager
def captured_log() -> Generator[list[str]]:
    """Read what the process wrote to the log while the block is open.

    The console SMS transport logs the code instead of sending it, which is how a developer
    gets it today and therefore how a test takes it. Through a sink of our own because loguru
    holds its stream from import time: `capsys` never sees this.
    """
    written: list[str] = []
    sink_id = logger.add(written.append, level="INFO")
    try:
        yield written
    finally:
        logger.remove(sink_id)


@contextmanager
def captured_statements() -> Generator[list[str]]:
    """Collect the SQL run while the block is open.

    For the handful of properties that are about the query rather than about the rows —
    how many statements a page costs, whether an ordering is total. The listener is on the
    `Engine` class rather than on one instance, because the application builds its own and a
    test that drives it over HTTP would otherwise hear nothing.
    """
    statements: list[str] = []

    def capture(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(Engine, "before_cursor_execute", capture)


async def wait_until_blocked(session: AsyncSession, attempts: int = 100) -> None:
    """Wait until some other connection is stuck on a lock, or give up and let the test say so."""
    stmt = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
    )
    for _ in range(attempts):
        if (await session.execute(stmt)).scalar_one() > 0:
            return
        await asyncio.sleep(0.05)
    never_waited = "nobody ever waited: the work under test was expected to block on a lock"
    raise AssertionError(never_waited)


BookFactory = Callable[..., Awaitable[Response]]
ConfirmFactory = Callable[..., Awaitable[str]]
SignInFactory = Callable[..., Awaitable[str]]


def alembic_config() -> Config:
    """Return the project Alembic configuration used by tests and deployment."""
    return Config(toml_file=PROJECT_ROOT / "pyproject.toml")


@pytest.fixture(scope="session")
def _postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(POSTGRES_IMAGE, username="postgres", password="postgres", dbname="ridebook") as pg:
        yield pg


@pytest.fixture(scope="session")
def _redis() -> Iterator[RedisContainer]:
    """Real Redis, because what is being tested is expiry, atomic counters and GETDEL.

    A hand-written fake would have to reimplement exactly those semantics, and it would agree
    with itself rather than with the server the code will actually talk to.
    """
    with RedisContainer(REDIS_IMAGE) as redis:
        yield redis


@pytest.fixture(scope="session")
def _minio() -> Iterator[MinioContainer]:
    """Real object storage, so uploads are exercised through the same SDK as production."""
    with MinioContainer(MINIO_IMAGE, access_key=MINIO_ACCESS_KEY, secret_key=MINIO_SECRET_KEY) as minio:
        yield minio


@pytest.fixture(scope="session", autouse=True)
def _configure_env(
    _postgres: PostgresContainer,
    _redis: RedisContainer,
    _minio: MinioContainer,
) -> Iterator[None]:
    """Point every config at the container and pin runtime modes before the app loads."""
    overrides = {
        "POSTGRES_HOST": _postgres.get_container_host_ip(),
        "POSTGRES_PORT": str(_postgres.get_exposed_port(5432)),
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": "postgres",
        "POSTGRES_DATABASE": "ridebook",
        "REDIS_HOST": _redis.get_container_host_ip(),
        "REDIS_PORT": str(_redis.get_exposed_port(6379)),
        "REDIS_PASSWORD": "",
        "REDIS_DB": "0",
        "VERIFICATION_SECRET": "test-verification-secret",
        "SESSION_TTL_DAYS": "30",
        "SESSION_RENEW_AFTER_HOURS": "24",
        "API_SMS_MODE": "console",
        "API_DEV_MODE": "false",
        "DISPATCHER_PASSWORD": ADMIN_PASSWORD,
        "S3_ENDPOINT": f"{_minio.get_container_host_ip()}:{_minio.get_exposed_port(9000)}",
        "S3_ACCESS_KEY": MINIO_ACCESS_KEY,
        "S3_SECRET_KEY": MINIO_SECRET_KEY,
        "S3_SECURE": "false",
        "S3_BUCKET": MEDIA_BUCKET,
        "MEDIA_MAX_UPLOAD_BYTES": str(MEDIA_MAX_UPLOAD_BYTES),
    }
    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    yield
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture(scope="session")
async def db_engine(_configure_env: None) -> AsyncIterator[AsyncEngine]:
    """A test-owned engine for schema setup, truncation, and clock manipulation."""
    from backend.config.database import DatabaseConfig

    engine = create_async_engine(DatabaseConfig().async_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
async def _schema(db_engine: AsyncEngine) -> None:
    """Create the test schema through the same Alembic path used in production."""
    del db_engine
    await asyncio.to_thread(command.upgrade, alembic_config(), "head")


@pytest.fixture(autouse=True)
async def _clean_tables(db_engine: AsyncEngine, _schema: None) -> None:
    """Truncate before each test so every test starts from an empty schema."""
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE booking, customer_session, customer, trip_price, trip_segment, trip_stop, "
                "route_price, route_stop, route, stop, city, trip, audit_log, "
                "content_block, media, vehicle, driver CASCADE",
            ),
        )


@pytest.fixture(scope="session")
async def redis_client(_configure_env: None) -> AsyncIterator[Redis]:
    """A test-owned client for clearing the verification store and reading what it holds."""
    del _configure_env
    from backend.config.redis import RedisConfig
    from backend.infrastructure.redis.client import redis_lifecycle

    async with redis_lifecycle(RedisConfig()) as client:
        yield client


@pytest.fixture(autouse=True)
async def _clean_redis(redis_client: Redis) -> None:
    """Start every test with an empty store, the same way the schema starts truncated.

    Codes and their limits are keyed by phone number, and tests reuse numbers freely; without
    this, one test's cooldown would refuse the next test's first send.
    """
    await redis_client.flushdb()


@pytest.fixture(scope="session")
async def _app(_schema: None) -> AsyncIterator[FastAPI]:
    from backend.api.app import app

    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=_app)
    async with AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN_PASSWORD}"}


@pytest.fixture
def stand_in(client: AsyncClient, admin_headers: dict[str, str]) -> StandInFactory:
    """Register a bus and a driver nobody else uses, for a run that must name both.

    A fresh pair per call rather than one shared pair: neither a machine nor a person can
    run two overlapping trips, and a test that builds several runs at once is usually not
    about that rule. The tests that are about it pass their own ids and get the conflict
    they came for.
    """
    serial = count(1)

    async def _stand_in() -> tuple[str, str]:
        number = next(serial)
        vehicle = await client.post(
            "/api/v1/admin/vehicles",
            json={
                "definition": {
                    "name": f"Подменный автобус {number}",
                    "description": "",
                    "plate": f"т{number:03d}тт99",
                    "seats": SEATS_MAX_COUNT,
                    "photos": [],
                    "is_public": False,
                },
            },
            headers=admin_headers,
        )
        vehicle.raise_for_status()
        driver = await client.post(
            "/api/v1/admin/drivers",
            json={
                "definition": {
                    "last_name": "Подменный",
                    "first_name": "Водитель",
                    "middle_name": f"№{number}",
                    "phone": f"+79{number:09d}",
                    "photo": None,
                    "is_public": False,
                },
            },
            headers=admin_headers,
        )
        driver.raise_for_status()
        return str(vehicle.json()["vehicle_id"]), str(driver.json()["driver_id"])

    return _stand_in


@pytest.fixture
def make_trip(client: AsyncClient, admin_headers: dict[str, str], stand_in: StandInFactory) -> TripFactory:
    def _with_place(stop: dict) -> dict:
        """Fill the dictionary fields from the display name.

        The API requires the city and the point explicitly — guessing them out of a string
        is what lets a typo become a city. Tests about schedules and seats should not have
        to say so twice, so the helper does it here, and tests that actually care about the
        dictionary pass `city`/`stop` themselves.

        It takes the label apart with the same function that puts it together, so a test
        that writes «Симферополь (Ашан)» gets back exactly that label from the API.
        """
        if "city" in stop and "stop" in stop:
            return stop
        name = str(stop["name"]).strip()
        city, point = split_stop_name(name)
        return {**stop, "city": city or name, "stop": point or name}

    async def _make_trip(
        *,
        seats: int = 10,
        price: str = "100.00",
        origin: str = "Москва",
        destination: str = "Казань",
        departure_at: str = FUTURE_DEPARTURE,
        stops: list[dict] | None = None,
        prices: list[dict] | None = None,
        vehicle_id: str | None = None,
        driver_id: str | None = None,
    ) -> dict:
        if stops is None:
            departure = datetime.fromisoformat(departure_at)
            arrival = (departure + timedelta(hours=2)).isoformat()
            stops = [
                {
                    "name": origin,
                    "arrival_at": None,
                    "departure_at": departure_at,
                    "pickup_allowed": True,
                    "dropoff_allowed": False,
                },
                {
                    "name": destination,
                    "arrival_at": arrival,
                    "departure_at": None,
                    "pickup_allowed": False,
                    "dropoff_allowed": True,
                },
            ]
        if prices is None:
            prices = [
                {"from_position": from_position, "to_position": to_position, "amount": price}
                for from_position in range(len(stops) - 1)
                if stops[from_position].get("pickup_allowed", True)
                for to_position in range(from_position + 1, len(stops))
                if stops[to_position].get("dropoff_allowed", True)
            ]
        if vehicle_id is None or driver_id is None:
            spare_vehicle, spare_driver = await stand_in()
            vehicle_id = vehicle_id if vehicle_id is not None else spare_vehicle
            driver_id = driver_id if driver_id is not None else spare_driver
        body = {
            "definition": {
                "stops": [_with_place(stop) for stop in stops],
                "prices": prices,
                "total_seats": seats,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        }
        response = await client.post("/api/v1/admin/trips", json=body, headers=admin_headers)
        response.raise_for_status()
        return response.json()

    return _make_trip


@pytest.fixture
def confirm_phone(client: AsyncClient, redis_client: Redis) -> ConfirmFactory:
    """Walk one number through the code flow and return the proof a booking will spend.

    Every call gets its own number unless one is named. Sharing a number would drag the send
    limits into tests that are not about them: five bookings per hour, a minute between two of
    them, and a race between anything confirming at once. Tests that need two bookings to
    belong to one passenger say so by passing the same number twice.

    The limits are cleared for the number anyway, so a named number can be reused freely —
    they are what `test_verification.py` is about.
    """

    async def _confirm(phone: str | None = None) -> str:
        phone = phone or f"+7999{next(_passenger_numbers):07d}"
        phone_key = normalize_phone(phone)
        await redis_client.delete(
            COOLDOWN_CACHE.key(PHONE_TEMPLATE, phone=phone_key),
            HOURLY_CACHE.key(PHONE_TEMPLATE, phone=phone_key),
        )
        with captured_log() as written:
            (await client.post("/api/v1/verification/codes", json={"phone": phone})).raise_for_status()
        # Matched against this number, not just any code in the log: several confirmations run
        # at once in the concurrency tests, and one sink sees every one of them.
        codes = re.findall(_CODE_FOR_PHONE.format(phone=re.escape(phone_key)), "".join(written))
        assert codes, f"the console transport was expected to log a code for {phone_key}"
        confirmed = await client.post(
            "/api/v1/verification/codes/confirm",
            json={"phone": phone, "code": codes[-1]},
        )
        confirmed.raise_for_status()
        return str(confirmed.json()["verification_id"])

    return _confirm


@pytest.fixture
def sign_in(client: AsyncClient, confirm_phone: ConfirmFactory) -> SignInFactory:
    """Sign a passenger in and return the token their requests will carry.

    Registers on the way in when the number is new, which is what a first visit does: the
    refusal is the flow, not a failure, and the same proof is reused for the second attempt.
    """

    async def _sign_in(phone: str | None = None, customer: dict | None = None) -> str:
        verification_id = await confirm_phone(phone)
        body: dict = {"verification_id": verification_id}
        opened = await client.post("/api/v1/sessions", json=body)
        if opened.status_code == HTTPStatus.NOT_FOUND:
            body["customer"] = customer or PASSENGER_NAME
            opened = await client.post("/api/v1/sessions", json=body)
        opened.raise_for_status()
        return str(opened.json()["token"])

    return _sign_in


@pytest.fixture
def book(client: AsyncClient, confirm_phone: ConfirmFactory) -> BookFactory:
    async def _book(
        trip_id: str,
        *,
        seats: int = 1,
        phone: str | None = None,
        customer: dict | None = None,
        verification_id: str | None = None,
        token: str | None = None,
        from_position: int = 0,
        to_position: int = -1,
        expected_unit_price: str | None = None,
        expected_price_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> Response:
        full_offer = (await client.get(f"/api/v1/trips/{trip_id}")).json()
        stops = full_offer["stops"]
        destination_position = to_position if to_position >= 0 else len(stops) - 1
        selected_offer = (
            full_offer
            if from_position == 0 and destination_position == len(stops) - 1
            else (
                await client.get(
                    f"/api/v1/trips/{trip_id}",
                    params={
                        "from_stop_id": stops[from_position]["trip_stop_id"],
                        "to_stop_id": stops[destination_position]["trip_stop_id"],
                    },
                )
            ).json()
        )
        headers = {"Idempotency-Key": idempotency_key or str(uuid4())}
        body = {
            "trip_id": trip_id,
            "from_stop_id": stops[from_position]["trip_stop_id"],
            "to_stop_id": stops[destination_position]["trip_stop_id"],
            "seats_count": seats,
            "expected_unit_price": expected_unit_price or selected_offer["price"],
            "expected_price_revision": expected_price_revision or selected_offer["price_revision"],
        }
        # A session says who is buying on its own; a phone proof needs the name beside it.
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        else:
            body["verification_id"] = verification_id or await confirm_phone(phone)
            body["customer"] = customer or PASSENGER_NAME
        return await client.post("/api/v1/bookings", headers=headers, json=body)

    return _book
