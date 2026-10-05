"""The verification-code transport: what runs, what really sends, and what may echo."""

from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis

from backend.application.errors import SmsDeliveryFailedError, SmsProviderNotConfiguredError
from backend.application.verification import VerificationService
from backend.config.api import ApiConfig, SmsMode
from backend.config.sms import SmsProviderConfig
from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache.verification_cache_service import VerificationCacheService
from backend.infrastructure.sms.di_providers import SmsDIProvider
from backend.infrastructure.sms.provider import (
    SmsProviderService,
    build_client,
    check_credentials,
)
from backend.infrastructure.sms.sms_service import ConsoleSmsService, DisabledSmsService
from tests.conftest import captured_log

_SENDER = "79001234567"
_TOKEN = "test-token"
_OK_BODY = {"message_id": "439166538239448536"}


async def _service(mode: SmsMode) -> object:
    """Resolve the transport the way the container does, then let its finalizer run.

    `SmsMode.PROVIDER` is deliberately not resolved here: that branch opens a real client and
    asks the live gateway to rule on the token. What it builds is covered directly instead,
    through `_adapter`.
    """
    provider = SmsDIProvider().sms_service(ApiConfig(sms_mode=mode))
    service = await anext(provider)
    await provider.aclose()
    return service


def _settings(*, echo_code: bool = False) -> SmsProviderConfig:
    """Build a gateway config without reading the developer's own `.env` credentials."""
    return SmsProviderConfig(api_key=SecretStr(_TOKEN), sender=_SENDER, echo_code=echo_code)


def _adapter(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[SmsProviderService, httpx.AsyncClient]:
    """Wire the adapter onto a transport that answers with whatever the test wants."""
    settings = _settings()
    client = build_client(settings, transport=httpx.MockTransport(handler))
    return SmsProviderService(client, settings), client


def test_the_console_transport_is_what_the_default_mode_selects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Console needs no account, no money and no moderation, so a fresh checkout runs on it.

    Built with neither the variable nor a `.env`: the suite pins the mode to console before
    the app loads, and a developer's own file may pin it to anything at all. Read either of
    them and the assertion would be about this machine rather than about the default it is
    here to guard.
    """
    monkeypatch.delenv("API_SMS_MODE", raising=False)

    assert ApiConfig(_env_file=None).sms_mode is SmsMode.CONSOLE


async def test_each_mode_selects_its_own_transport() -> None:
    assert isinstance(await _service(SmsMode.CONSOLE), ConsoleSmsService)
    assert isinstance(await _service(SmsMode.DISABLED), DisabledSmsService)


async def test_the_console_transport_writes_the_code_where_a_developer_sees_it() -> None:
    """The code is visible in the log, and that is the working state of the default mode.

    Read through a loguru sink of our own: loguru holds its stream from import time, so
    `capsys` never sees this output.
    """
    with captured_log() as written:
        await ConsoleSmsService().send_verification_code("+79991234567", "123456")

    log = "".join(written)
    assert "+79991234567" in log
    assert "123456" in log
    assert "только в разработке" in log, "whoever deployed this has to see the warning"


async def test_an_unconfigured_transport_refuses_loudly_instead_of_dropping_the_code() -> None:
    """Silence is not an option: without a code nobody can book, and that has to be visible at once."""
    with pytest.raises(SmsProviderNotConfiguredError):
        await DisabledSmsService().send_verification_code("+79991234567", "123456")


async def test_the_gateway_is_asked_to_send_in_the_shape_it_expects() -> None:
    """Bare digits and the rented number as sender: both are what the gateway rejects a call for."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = httpx.Response(200, content=request.content).json()
        return httpx.Response(200, json=_OK_BODY)

    service, client = _adapter(handler)
    try:
        await service.send_verification_code("+79991234567", "123456")
    finally:
        await client.aclose()

    assert seen["url"] == "https://api.exolve.ru/messaging/v1/SendSMS"
    assert seen["body"] == {
        "number": _SENDER,
        "destination": "79991234567",
        "text": "Ridebook: код 123456",
    }
    assert seen["auth"] == f"Bearer {_TOKEN}", "the token travels in a header, not in the body"


def test_a_delivering_transport_stays_quiet_unless_told_otherwise() -> None:
    """The default is silence: the code is on a phone now, so it has a second holder."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200)))

    assert SmsProviderService(client, _settings()).echoes_the_code is False, "a real send prints nothing"
    assert SmsProviderService(client, _settings(echo_code=True)).echoes_the_code is True, (
        "the hole is opened deliberately, for the length of a check"
    )


@pytest.mark.parametrize("status", [400, 429, 500, 504])
async def test_a_refused_send_is_a_failure_and_not_a_send(status: int) -> None:
    """This gateway reports failure with the status code, so the status line decides."""
    service, client = _adapter(lambda _: httpx.Response(status, json={"message": "nope"}))
    try:
        with pytest.raises(SmsDeliveryFailedError):
            await service.send_verification_code("+79991234567", "123456")
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("status", "reason"),
    [(401, "токен не принят"), (403, "доступ запрещён"), (404, "номер отправителя не найден")],
)
async def test_what_only_an_env_edit_can_fix_is_not_a_failed_send(status: int, reason: str) -> None:
    """These fail identically for every number until somebody edits `.env` — a different error."""
    service, client = _adapter(lambda _: httpx.Response(status, json={"message": reason}))
    try:
        with pytest.raises(SmsProviderNotConfiguredError):
            await service.send_verification_code("+79991234567", "123456")
    finally:
        await client.aclose()


async def test_a_gateway_that_never_answered_fails_instead_of_pretending() -> None:
    """A code the passenger will never read must not hold their number's slot for a minute."""

    def handler(request: httpx.Request) -> httpx.Response:
        message = "gate is down"
        raise httpx.ConnectError(message, request=request)

    service, client = _adapter(handler)
    try:
        with pytest.raises(SmsDeliveryFailedError):
            await service.send_verification_code("+79991234567", "123456")
    finally:
        await client.aclose()


async def test_a_token_the_gateway_refuses_stops_the_process_at_startup() -> None:
    """It would fail for every number until somebody edits `.env`, so it is not worth booting on."""
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(401, json={"message": "authorization token is invalid"})

    client = build_client(_settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(SmsProviderNotConfiguredError):
            await check_credentials(client)
    finally:
        await client.aclose()

    assert seen["url"].endswith("/number/customer/v1/GetList"), "the check reads, it does not send"


async def test_a_gateway_that_is_merely_down_does_not_stop_the_process() -> None:
    """Somebody else's outage may be over by the first booking; refusing to boot helps nobody."""

    def unreachable(request: httpx.Request) -> httpx.Response:
        message = "gate is down"
        raise httpx.ConnectError(message, request=request)

    for handler in (unreachable, lambda _: httpx.Response(500, json={"message": "oops"})):
        client = build_client(_settings(), transport=httpx.MockTransport(handler))
        try:
            await check_credentials(client)
        finally:
            await client.aclose()


async def test_a_delivered_code_is_never_echoed_back(redis_client: Redis) -> None:
    """The echo closes with the transport's own answer, without anyone remembering to."""

    class DeliveringSmsService:
        echoes_the_code = False

        async def send_verification_code(self, phone: str, code: str) -> None:
            del phone, code

    config = VerificationConfig(secret="test-verification-secret")
    service = VerificationService(
        cache=VerificationCacheService(redis_client, config),
        sms_service=DeliveringSmsService(),
        config=config,
    )

    sent = await service.send_code("+79995550001")

    assert sent.code is None
