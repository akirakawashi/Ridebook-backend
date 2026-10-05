"""FastAPI dependencies that recognise a signed-in passenger."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.application.errors import CustomerUnauthorizedError
from backend.application.sessions import CustomerProfileDTO, CustomerSessionService

_bearer_scheme = HTTPBearer(auto_error=False, description="Passenger session token from POST /sessions")

BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)]


@inject
async def require_customer(
    service: FromDishka[CustomerSessionService],
    credentials: BearerCredentials,
) -> CustomerProfileDTO:
    """Resolve the passenger behind a session token, refusing anything else."""
    return await service.authenticate(credentials.credentials if credentials else None)


@inject
async def optional_customer(
    service: FromDishka[CustomerSessionService],
    credentials: BearerCredentials,
) -> CustomerProfileDTO | None:
    """Resolve the passenger if one is signed in, and say so plainly if nobody is.

    A missing token means an anonymous caller, which some endpoints allow. A token that is
    present but dead is still an error: the passenger believes they are signed in, and quietly
    serving them as a stranger would file their booking under nobody.
    """
    if credentials is None or not credentials.credentials:
        return None
    return await service.authenticate(credentials.credentials)


def session_token(credentials: BearerCredentials) -> str:
    """Return the raw token this request carried, for the endpoint that closes it.

    Refuses rather than returning an empty string: a caller with no token has no session to
    close, and handing the service `""` would send it looking up the digest of nothing.
    """
    if credentials is None or not credentials.credentials:
        raise CustomerUnauthorizedError
    return credentials.credentials
