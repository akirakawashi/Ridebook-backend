"""What a passenger is told when a store this service stands on is unreachable.

The boundary that turns these failures into a 503 is the one piece of error handling nothing
else exercises: every other test runs against a healthy container, so a regression here would
surface as a 500 in production and nowhere before it.
"""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from backend.api.app import setup_logging
from backend.application.errors import is_database_unavailable
from backend.infrastructure.database.repositories import TripRepository
from backend.infrastructure.redis.cache import VerificationCacheService
from tests.conftest import StandInFactory

REFUSED = "connection refused"
SELECT_ONE = "SELECT 1"
DUPLICATE_KEY = "duplicate key value violates unique constraint"
DATABASE_PASSWORD = "n0body-should-read-this"


@contextmanager
def _application_log() -> Generator[list[str]]:
    """Read what the handler the application installs writes, not what a fresh one would.

    `diagnose` is configured per handler, so a sink added here would come with loguru's
    defaults and would prove nothing about the one `create_app` sets up. This installs the
    real one, pointed at a list, and puts it back afterwards.
    """
    written: list[str] = []
    setup_logging(written.append)
    try:
        yield written
    finally:
        setup_logging()


CODES_URL = "/api/v1/verification/codes"
TRIPS_URL = "/api/v1/trips"


async def test_an_unreachable_redis_is_reported_as_the_verification_service_being_down(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not a 500: the passenger is told which door is shut, and that trying again may work."""

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise RedisConnectionError(REFUSED)

    monkeypatch.setattr(VerificationCacheService, "hold_send_slot", refuse)

    response = await client.post(CODES_URL, json={"phone": "+79991234567"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "INFRASTRUCTURE_REDIS_UNAVAILABLE"


async def test_an_unreachable_database_is_not_reported_as_the_cache_being_down(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two branches must stay apart, or an outage sends everyone to look in the wrong place."""

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise OperationalError(SELECT_ONE, {}, Exception(REFUSED))

    monkeypatch.setattr(TripRepository, "list_public_page", refuse)

    response = await client.get(TRIPS_URL, params={"limit": 1})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "INFRASTRUCTURE_DATABASE_UNAVAILABLE"


async def test_an_infrastructure_traceback_does_not_print_what_the_frames_held(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The report of a failure must not be a dump of the stack that failed.

    Every one of these boundaries logs with a traceback, and a traceback passes through the
    frames that hold a database DSN, the password a dispatcher's request arrived with, or the
    code a passenger has just typed. Under loguru's default `diagnose` those values are
    printed beside the source lines that name them — and the console SMS transport writes
    codes into the same log, so one file would be enough to sign in as anybody.
    """

    # Stands in for the driver: the secret is passed down and the failure happens with it
    # sitting in the caller's frame, which is where `diagnose` reads values from.
    def connect(_password: str) -> None:
        raise OperationalError(SELECT_ONE, {}, Exception(REFUSED))

    async def refuse(*_args: object, **_kwargs: object) -> None:
        connect(DATABASE_PASSWORD)

    monkeypatch.setattr(TripRepository, "list_public_page", refuse)

    with _application_log() as written:
        response = await client.get(TRIPS_URL, params={"limit": 1})

    assert response.status_code == 503
    logged = "".join(written)
    assert "Infrastructure error" in logged, "the failure itself still has to be reported"
    assert REFUSED in logged, "and so does what went wrong"
    assert DATABASE_PASSWORD not in logged


async def test_a_violated_constraint_is_not_reported_as_the_database_being_down(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A constraint this service broke is its own defect, not an outage in PostgreSQL.

    `IntegrityError` descends from `DBAPIError` along with every malformed statement, so a
    boundary that matches the ancestor answers 503 «база данных временно недоступна» on a
    perfectly healthy database — and the real conflict never reaches anyone who could fix it,
    because the log line above it says the infrastructure blinked. Reaching the server-error
    boundary is the point: it is the one outcome that stays visible.
    """

    async def violate(*_args: object, **_kwargs: object) -> None:
        raise IntegrityError(SELECT_ONE, {}, Exception(DUPLICATE_KEY))

    monkeypatch.setattr(TripRepository, "list_public_page", violate)

    with pytest.raises(IntegrityError):
        await client.get(TRIPS_URL, params={"limit": 1})


def test_a_dbapi_error_is_an_outage_only_when_the_connection_is_gone() -> None:
    """The one distinction no request can demonstrate: the same class, both answers.

    Everything else the rule accepts already arrives through the tests above; this is the
    line that used to be missing, and it is drawn by one attribute rather than by a type.
    """
    invalidated = DBAPIError(SELECT_ONE, {}, Exception(REFUSED))
    invalidated.connection_invalidated = True

    assert is_database_unavailable(invalidated)
    assert not is_database_unavailable(DBAPIError(SELECT_ONE, {}, Exception(REFUSED)))


async def test_a_rule_written_into_a_request_model_reaches_the_client_in_its_own_words(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """One envelope for every error this API gives, whoever raised it.

    Rules live in two places and are broken in two ways: a use case refuses and raises, and a
    request model refuses before any use case runs. Answered in FastAPI's own `{"detail": …}`,
    the second kind reached a client that parses one format and came out as «Проверьте
    введённые данные» — which is every rule in every model, all of them written in Russian for
    the person who has to correct the form.
    """
    refused = await client.post(
        "/api/v1/admin/dictionary/cities",
        json={"name": "   "},
        headers=admin_headers,
    )

    assert refused.status_code == 422
    assert refused.json() == {
        "error": {"code": "REQUEST_INVALID", "message": "название не может быть пустым"},
    }


async def test_a_rule_pydantic_wrote_itself_still_names_the_field(
    client: AsyncClient,
    admin_headers: dict[str, str],
    stand_in: StandInFactory,
) -> None:
    """Not every rule has words of its own — a bound written as `le=` is phrased by pydantic.

    Those reach the dispatcher with the field in front of them, which is the difference
    between «total_seats: Input should be less than or equal to 1000» and a form that says
    only that something, somewhere, is wrong.
    """
    vehicle_id, driver_id = await stand_in()
    departure = datetime.now(UTC) + timedelta(days=1)

    refused = await client.post(
        "/api/v1/admin/trips",
        json={
            "definition": {
                "stops": [
                    {
                        "name": name,
                        "city": name,
                        "stop": name,
                        "arrival_at": None if index == 0 else (departure + timedelta(hours=1)).isoformat(),
                        "departure_at": departure.isoformat() if index == 0 else None,
                        "pickup_allowed": index == 0,
                        "dropoff_allowed": index == 1,
                    }
                    for index, name in enumerate(("Симферополь", "Ялта"))
                ],
                "prices": [{"from_position": 0, "to_position": 1, "amount": "100.00"}],
                "total_seats": 5000,
                "vehicle_id": vehicle_id,
                "driver_id": driver_id,
            },
        },
        headers=admin_headers,
    )

    assert refused.status_code == 422
    message = refused.json()["error"]["message"]
    assert message.startswith("definition.total_seats:"), message


async def test_a_bad_query_parameter_is_named_without_the_half_of_the_request_it_came_from(
    client: AsyncClient,
) -> None:
    """«limit», not «query.limit»: which half of the request a value came from is our business.

    FastAPI puts that in front of the path — body, query, path, header, cookie — and it is the
    only part of `loc` a person reading the message has no use for.
    """
    refused = await client.get("/api/v1/trips/cities/suggest", params={"query": "ял", "limit": 999})

    assert refused.status_code == 422
    assert refused.json()["error"]["message"].startswith("limit:")
