"""The transport that really delivers a verification code. Today that is MTS Exolve.

Everything around this module is named for the job rather than the provider —
`SmsProviderConfig`, `SMS_*`, `API_SMS_MODE=provider` — so that changing provider is a rewrite
of this one file and nothing else. What is inside it is Exolve's wire protocol and not a
generic client: the path `messaging/v1/SendSMS`, a bearer token, and a `destination` field.

Unlike the gateway before it, this one reports failure with the status code: a refusal is a
4xx or a 5xx, not a 200 with the bad news buried in the body. So there is no three-shaped
refusal parser here any more — the status line is trusted, and the body is read only to put a
reason in the log.

Known gap: an accepted message is not a delivered one. The gateway takes the message and
answers with an id long before an operator has handed anything to a handset, and a later
refusal never reaches this process. A passenger can therefore be told a code is on its way
when it is not. Closing that means an endpoint for delivery callbacks; it is not built while
refusals are rare.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from loguru import logger

from backend.application.errors import SmsDeliveryFailedError, SmsProviderNotConfiguredError
from backend.application.verification.sms import SmsService
from backend.config.sms import SmsProviderConfig

#: What arrives on the passenger's phone. One line, no link, no call to action: a message
#: with any of those in it is what a provider's moderation exists to hold up.
_MESSAGE = "Ridebook: код {code}"

_SEND_SELECTOR = "messaging/v1/SendSMS"

#: Read-only listing of the numbers this account owns, used to have the gateway rule on the
#: token at startup. Every field of its body is optional, so one row is the cheapest question
#: that still requires being logged in to answer.
_NUMBERS_SELECTOR = "number/customer/v1/GetList"

#: Statuses that mean nobody finished configuring this install, as opposed to one message
#: that failed to go out. `404` belongs here with the two authentication statuses: the
#: gateway spends it on "source number not found", which is `SMS_SENDER` being wrong — and
#: that is wrong for every number in the country until a person edits `.env`.
_CONFIGURATION_FAULTS = frozenset({httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND})


def _reason(response: httpx.Response) -> str:
    """Pull something human out of a failed response, for the log and nowhere else.

    The passenger never sees this. It names our account and our configuration, and there is
    nothing they could do with it — `SmsDeliveryFailedError` says "try again" instead.
    """
    try:
        content = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(content, dict):
        return str(content.get("message") or content.get("error") or content)
    return str(content)[:200]


def _take_body(response: httpx.Response) -> dict[str, Any]:
    """Return the parsed body of an accepted call, or raise what the status code described."""
    if response.status_code in _CONFIGURATION_FAULTS:
        logger.error(
            "[sms/provider] шлюз не принял доступы: HTTP {} {}", response.status_code, _reason(response)
        )
        raise SmsProviderNotConfiguredError
    if not response.is_success:
        logger.error("[sms/provider] шлюз отказал: HTTP {} {}", response.status_code, _reason(response))
        raise SmsDeliveryFailedError

    try:
        content = response.json()
    except ValueError as error:
        logger.error("[sms/provider] ответ не разобран: {!r}", response.text[:200])
        raise SmsDeliveryFailedError from error
    return content if isinstance(content, dict) else {}


def build_client(
    settings: SmsProviderConfig, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """Build the client every send goes through.

    The token lives on the client rather than at the call sites, so no request can be built
    that forgot it, and it is never at risk of ending up in a body or a query string where a
    proxy log would keep it.

    ``transport`` is httpx's own seam, left open so that tests exercise this exact function
    instead of assembling a look-alike client that could drift away from it.
    """
    return httpx.AsyncClient(
        base_url=settings.base_url,
        headers={
            "Authorization": f"Bearer {settings.api_key.get_secret_value()}",
            "User-Agent": "Ridebook/0.1",
        },
        timeout=settings.timeout_seconds,
        transport=transport,
    )


async def check_credentials(client: httpx.AsyncClient) -> None:
    """Have the gateway rule on the token, and raise if it refused it.

    The same idea as the Redis ping in `backend.infrastructure.redis.client`, with one
    difference: only a *refused* token stops the process. A gateway that did not answer, or
    answered with a fault of its own, is somebody else's outage and may well be over before
    the first booking — while a token it rejected will be rejected for every number until a
    person edits `.env`, and learning that at startup is far cheaper than learning it from a
    passenger who never got a code.
    """
    try:
        response = await client.post(_NUMBERS_SELECTOR, json={"limit": 1})
    except httpx.HTTPError as error:
        logger.warning("[sms/provider] шлюз недоступен при старте, доступы не проверены: {}", error)
        return

    if response.status_code in _CONFIGURATION_FAULTS:
        logger.error(
            "[sms/provider] шлюз не принял доступы: HTTP {} {}", response.status_code, _reason(response)
        )
        raise SmsProviderNotConfiguredError
    if not response.is_success:
        logger.warning(
            "[sms/provider] шлюз ответил HTTP {} на проверку доступов, они не проверены",
            response.status_code,
        )
        return
    logger.debug("[sms/provider] доступы приняты шлюзом")


@asynccontextmanager
async def sms_provider_lifecycle(settings: SmsProviderConfig) -> AsyncGenerator[httpx.AsyncClient]:
    """Open one checked client for the whole process and close it on shutdown.

    One client, not one per code: a fresh client means a fresh TLS handshake, paid for in
    seconds while a passenger sits in front of the form waiting for a message.
    """
    client = build_client(settings)
    try:
        await check_credentials(client)
        yield client
    finally:
        await client.aclose()
        logger.debug("[sms/provider] клиент закрыт")


class SmsProviderService(SmsService):
    """Send the code through the provider's HTTP gateway."""

    def __init__(self, client: httpx.AsyncClient, settings: SmsProviderConfig) -> None:
        """Bind the shared client and the number every message goes out from."""
        self._client = client
        self._sender = settings.sender
        # An instance attribute, not a class one: unlike the console transport, this one
        # really delivers, so showing the code as well is a decision per deployment rather
        # than a property of the transport.
        self.echoes_the_code = settings.echo_code

    async def send_verification_code(self, phone: str, code: str) -> None:
        """Hand one code to the gateway, or fail loudly enough for the caller to roll back."""
        payload = {
            "number": self._sender,
            # The gateway wants bare digits; `normalize_phone` produced `+7XXXXXXXXXX`.
            "destination": phone.removeprefix("+"),
            "text": _MESSAGE.format(code=code),
        }

        try:
            response = await self._client.post(_SEND_SELECTOR, json=payload)
        except httpx.HTTPError as error:
            logger.error("[sms/provider] запрос не дошёл до шлюза: {}", error)
            raise SmsDeliveryFailedError from error

        # Not retried, here or anywhere above. A repeat of what the gateway already accepted
        # is a second message and a second charge, and the passenger reads two different codes
        # of which only the last one works. `VerificationService` throws the code away on this
        # exception, so the passenger asks again — knowingly, and only if they still want to.
        body = _take_body(response)

        logger.info("[sms/provider] отправлен код: to={} message_id={}", phone, body.get("message_id"))

        if self.echoes_the_code:
            logger.warning("[sms/provider] код виден в логе и в ответе API — так можно только в разработке")
            logger.info("[sms/provider] to={} code={}", phone, code)
