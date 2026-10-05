"""FastAPI dependency for dispatcher (admin) shared-password authentication."""

import secrets
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.application.errors import DispatcherForbiddenError, DispatcherUnauthorizedError
from backend.config.dispatcher import DispatcherConfig

_bearer_scheme = HTTPBearer(auto_error=False, description="Dispatcher access password")


def password_matches(received: str, expected: str) -> bool:
    """Compare the password a request arrived with against the configured one, in bytes.

    `secrets.compare_digest` refuses two strings outright unless both are pure ASCII, and it
    raises `TypeError` rather than returning False. Nothing catches that: it is not an
    `ApplicationError`, so it passes every handler and comes out as a 500. Two ways in, and
    the project invites both — `DISPATCHER_PASSWORD=Автобус2024` in a Russian-speaking
    project would 500 every admin request including the ones with the right password, and a
    stranger sending `Authorization: Bearer é` gets a 500 where a 403 belongs.

    Bytes have no such rule. Starlette decoded the header one character per byte, so encoding
    it back the same way recovers exactly what the client put on the wire — which also means
    a password that is not ASCII works rather than merely stops crashing, because a client
    sending one sends it as UTF-8, and UTF-8 is how `.env` was read.
    """
    return secrets.compare_digest(received.encode("latin-1"), expected.encode())


@inject
async def require_dispatcher(
    config: FromDishka[DispatcherConfig],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> None:
    """Guard admin endpoints with the shared dispatcher password (Bearer token)."""
    if credentials is None or not credentials.credentials:
        raise DispatcherUnauthorizedError
    if not password_matches(credentials.credentials, config.password.get_secret_value()):
        raise DispatcherForbiddenError
