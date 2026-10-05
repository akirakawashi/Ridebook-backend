"""Phone verification: what it takes to prove a number, and what it costs to guess one."""

import asyncio
import hmac
import re
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis

from backend.application.errors import SmsProviderNotConfiguredError, VerificationCodeExpiredError
from backend.application.verification import ConfirmedPhoneDTO, VerificationService
from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache import CacheKeyspace, VerificationCacheService
from backend.infrastructure.redis.cache.verification_cache_service import (
    CODE_CACHE,
    COOLDOWN_CACHE,
    HOURLY_CACHE,
    PHONE_TEMPLATE,
)
from backend.infrastructure.sms.sms_service import ConsoleSmsService, DisabledSmsService
from tests.conftest import captured_log

CODES_URL = "/api/v1/verification/codes"
CONFIRM_URL = "/api/v1/verification/codes/confirm"

PHONE = "+79991234567"
PHONE_AS_TYPED = "8 (999) 123-45-67"
PHONE_DISPLAYED = "+7 999 123-45-67"
WRONG_CODE = "000000"
CONCURRENT_CONFIRMATIONS = 5
#: Guesses fired at one code together — comfortably more than any budget the config allows.
CONCURRENT_GUESSES = 25

_CODE_IN_LOG = re.compile(r"code=(\d+)")


def _sent_code(written: list[str]) -> str:
    """Return the last code the console transport wrote."""
    codes = _CODE_IN_LOG.findall("".join(written))
    assert codes, "the console transport was expected to log a code"
    return codes[-1]


async def _request_code(client: AsyncClient, phone: str = PHONE) -> tuple[dict, str]:
    """Ask for a code and return both the response body and the code that went out."""
    with captured_log() as written:
        response = await client.post(CODES_URL, json={"phone": phone})
    response.raise_for_status()
    return response.json(), _sent_code(written)


def _config() -> VerificationConfig:
    """Read the same limits the running app was configured with."""
    return VerificationConfig()


def _service(redis_client: Redis, sms_service: ConsoleSmsService | DisabledSmsService) -> VerificationService:
    """Build the service directly, for the parts that no endpoint exposes yet."""
    config = _config()
    return VerificationService(VerificationCacheService(redis_client, config), sms_service, config)


def _key(keyspace: CacheKeyspace, phone: str) -> str:
    """Render one of the service's own keys, so a test cannot drift from the implementation."""
    return keyspace.key(PHONE_TEMPLATE, phone=phone)


async def _clear_cooldown(redis_client: Redis, phone: str = PHONE) -> None:
    """Drop the pause between sends, for tests that are about the hourly allowance instead."""
    await redis_client.delete(_key(COOLDOWN_CACHE, phone))


async def test_a_confirmed_code_hands_out_a_proof(client: AsyncClient) -> None:
    """The whole handshake: ask, receive, confirm, walk away with something to spend."""
    _, code = await _request_code(client)

    response = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})

    assert response.status_code == 200
    body = response.json()
    assert body["phone"] == PHONE_DISPLAYED, "`phone` means one thing everywhere: what a person reads"
    assert body["verification_id"]
    assert datetime.fromisoformat(body["expires_at"]) > datetime.now(UTC)


async def test_the_same_number_is_recognised_however_it_was_typed(client: AsyncClient) -> None:
    """A code asked for as «8 (999) …» is confirmed by typing «+7 999 …», and the other way."""
    _, code = await _request_code(client, phone=PHONE_AS_TYPED)

    response = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})

    assert response.status_code == 200
    assert response.json()["phone"] == PHONE_DISPLAYED


async def test_the_code_comes_back_while_nothing_is_delivered(client: AsyncClient) -> None:
    """On the console transport the code is already readable in the log — the screen is no wider.

    Echoed so the product can be shown to a customer without paying for a message. Checked
    against the code that was actually sent, not merely for presence: a field that returns
    some other six digits would look right and confirm nothing.
    """
    body, code = await _request_code(client)

    assert body["code"] == code
    confirmed = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": body["code"]})
    assert confirmed.status_code == 200


async def test_the_stored_code_is_not_the_code(client: AsyncClient, redis_client: Redis) -> None:
    """What the store holds is a keyed digest: reading it is not enough to answer the message."""
    _, code = await _request_code(client)

    stored = await redis_client.get(_key(CODE_CACHE, PHONE))

    assert stored is not None
    assert stored != code
    assert len(stored) == 64, "a sha256 digest in hex"


async def test_a_second_code_cannot_be_asked_for_right_away(client: AsyncClient) -> None:
    """The pause between sends is what keeps a tapped button from becoming a bill."""
    await _request_code(client)

    response = await client.post(CODES_URL, json={"phone": PHONE})

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "VERIFICATION_TOO_SOON"


async def test_the_hourly_allowance_runs_out(client: AsyncClient, redis_client: Redis) -> None:
    """Waiting out the pause each time still ends: one number gets a fixed number of codes."""
    limit = _config().hourly_send_limit
    for _ in range(limit):
        await _request_code(client)
        await _clear_cooldown(redis_client)

    response = await client.post(CODES_URL, json={"phone": PHONE})

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "VERIFICATION_SEND_LIMIT_REACHED"


async def test_guessing_costs_the_code_itself(client: AsyncClient) -> None:
    """Wrong entries are counted, and the last one destroys the code rather than the patience.

    This is what makes brute force a matter of the send limits: after the budget is spent, the
    correct code no longer works either, and only a new message can help.
    """
    _, code = await _request_code(client)
    attempts = _config().max_attempts

    for attempt in range(1, attempts):
        response = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": WRONG_CODE})
        assert response.status_code == 400, f"attempt {attempt} should be refused, not fatal"
        assert response.json()["error"]["code"] == "VERIFICATION_CODE_INVALID"

    exhausted = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": WRONG_CODE})
    assert exhausted.status_code == 429
    assert exhausted.json()["error"]["code"] == "VERIFICATION_ATTEMPTS_EXHAUSTED"

    too_late = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})
    assert too_late.status_code == 410
    assert too_late.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


async def test_one_message_can_be_confirmed_only_once(client: AsyncClient) -> None:
    """The code is spent on confirmation, whether or not the proof is ever used."""
    _, code = await _request_code(client)
    assert (await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})).status_code == 200

    repeated = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})

    assert repeated.status_code == 410
    assert repeated.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


async def test_one_message_yields_one_proof_under_concurrency(
    client: AsyncClient,
    redis_client: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same correct code entered several times at once produces a single proof.

    Confirming reads the code and then destroys it, and everything between those two steps is
    a window in which a second request can read the same code. Left open, each of them walks
    away with a proof of its own — and a proof is what a booking will be made against.

    Ordinary concurrency does not reliably reproduce that window: replies come back fast
    enough that one request usually finishes both steps before the next starts reading. So the
    window is held open on purpose — every reader waits until all of them have read — which
    is the state the atomic take has to survive.
    """
    _, code = await _request_code(client)
    config = _config()
    cache = VerificationCacheService(redis_client, config)
    readers = asyncio.Barrier(CONCURRENT_CONFIRMATIONS)
    read_digest = cache.stored_digest

    async def read_and_wait_for_everyone(phone: str) -> str | None:
        digest = await read_digest(phone)
        await readers.wait()
        return digest

    monkeypatch.setattr(cache, "stored_digest", read_and_wait_for_everyone)
    service = VerificationService(cache, ConsoleSmsService(), config)

    outcomes = await asyncio.gather(
        *(service.confirm(PHONE, code) for _ in range(CONCURRENT_CONFIRMATIONS)),
        return_exceptions=True,
    )

    proofs = [outcome for outcome in outcomes if isinstance(outcome, ConfirmedPhoneDTO)]
    refusals = [outcome for outcome in outcomes if isinstance(outcome, VerificationCodeExpiredError)]
    assert len(proofs) == 1, "one delivered message must buy exactly one proof"
    assert len(refusals) == CONCURRENT_CONFIRMATIONS - 1


async def test_guesses_arriving_together_share_one_budget(
    client: AsyncClient,
    redis_client: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A code is compared against no more guesses than its budget pays for, however they arrive.

    The budget is what makes six digits a secret: a million variants against a handful of
    guesses per message. Charged after the comparison instead of before it, the budget limits
    rounds of guessing rather than guesses, and everything that arrives together is compared.

    So the window is held open on purpose — every guess waits until all of them have read the
    digest — and comparisons are counted rather than answers: a guess refused for an empty
    budget and a guess refused for being wrong look the same from the outside.
    """
    await _request_code(client)
    config = _config()
    cache = VerificationCacheService(redis_client, config)
    readers = asyncio.Barrier(CONCURRENT_GUESSES)
    read_digest = cache.stored_digest

    async def read_and_wait_for_everyone(phone: str) -> str | None:
        digest = await read_digest(phone)
        await readers.wait()
        return digest

    monkeypatch.setattr(cache, "stored_digest", read_and_wait_for_everyone)
    comparisons = 0
    compare_digest = hmac.compare_digest

    def counted_comparison(stored: str, entered: str) -> bool:
        nonlocal comparisons
        comparisons += 1
        return compare_digest(stored, entered)

    monkeypatch.setattr(hmac, "compare_digest", counted_comparison)
    service = VerificationService(cache, ConsoleSmsService(), config)

    outcomes = await asyncio.gather(
        *(service.confirm(PHONE, WRONG_CODE) for _ in range(CONCURRENT_GUESSES)),
        return_exceptions=True,
    )

    assert not [outcome for outcome in outcomes if isinstance(outcome, ConfirmedPhoneDTO)]
    assert comparisons <= config.max_attempts, "a guess charged past the budget must not be compared"


async def test_confirming_without_a_code_in_flight_is_not_an_invalid_code(client: AsyncClient) -> None:
    """Nothing was sent, so nothing can be wrong — the answer is «ask for a code»."""
    response = await client.post(CONFIRM_URL, json={"phone": PHONE, "code": "123456"})

    assert response.status_code == 410
    assert response.json()["error"]["code"] == "VERIFICATION_CODE_EXPIRED"


@pytest.mark.parametrize("phone", ["12345", "+1 202 555 0134", "не телефон"])
async def test_a_number_that_cannot_be_dialled_is_refused(client: AsyncClient, phone: str) -> None:
    """Refused at the edge: a number nothing can be sent to must not reserve limits either."""
    response = await client.post(CODES_URL, json={"phone": phone})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VERIFICATION_PHONE_INVALID"


async def test_a_proof_is_spent_exactly_once(client: AsyncClient, redis_client: Redis) -> None:
    """What the booking flow will rely on: one confirmation, one booking.

    No endpoint spends a proof yet — that is the next step — so this goes through the service.
    """
    _, code = await _request_code(client)
    confirmed = (await client.post(CONFIRM_URL, json={"phone": PHONE, "code": code})).json()
    service = _service(redis_client, ConsoleSmsService())

    first = await service.take_confirmed_phone(confirmed["verification_id"])
    second = await service.take_confirmed_phone(confirmed["verification_id"])

    assert first == PHONE
    assert second is None


async def test_a_send_that_never_left_costs_the_passenger_nothing(redis_client: Redis) -> None:
    """A transport failure must not hold the slot or spend the hourly allowance.

    Unlike a booking email, there is no screen already showing what the message would say: a
    passenger who gets nothing has no way forward, so they must at least be able to retry.
    """
    refusing = _service(redis_client, DisabledSmsService())

    with pytest.raises(SmsProviderNotConfiguredError):
        await refusing.send_code(PHONE)

    assert await redis_client.exists(_key(COOLDOWN_CACHE, PHONE)) == 0, "the slot must be released"
    assert await redis_client.exists(_key(HOURLY_CACHE, PHONE)) == 0, "the allowance must be refunded"
    assert await redis_client.exists(_key(CODE_CACHE, PHONE)) == 0, "no code may be left waiting"

    working = _service(redis_client, ConsoleSmsService())
    assert (await working.send_code(PHONE)).expires_at > datetime.now(UTC)


async def test_codes_and_limits_expire_on_their_own(client: AsyncClient, redis_client: Redis) -> None:
    """Every key written here carries a deadline; nothing accumulates waiting to be cleaned."""
    await _request_code(client)
    config = _config()

    deadlines = {
        _key(CODE_CACHE, PHONE): config.code_ttl_seconds,
        _key(COOLDOWN_CACHE, PHONE): config.resend_interval_seconds,
        _key(HOURLY_CACHE, PHONE): 3600,
    }

    for key, configured in deadlines.items():
        ttl = await redis_client.ttl(key)
        assert 0 < ttl <= configured, f"{key} must expire within its configured window"
