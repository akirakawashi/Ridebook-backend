"""What the transport knows about the caller, read in one place."""

from fastapi import Request

from backend.application.sessions import ClientContextDTO

_FORWARDED_FOR = "x-forwarded-for"
_USER_AGENT = "user-agent"


def client_ip(request: Request) -> str | None:
    """Return the address this service accepted the connection from.

    The **rightmost** entry of ``X-Forwarded-For`` is the only one worth reading: our own nginx
    appends the address it saw, and everything to the left of it was sent by the client and can
    say anything at all. Taking the leftmost — the usual reading — would let a caller name any
    address they like, which matters because this ends up on the screen showing a passenger
    where their account was signed in from.
    """
    forwarded = request.headers.get(_FORWARDED_FOR)
    if forwarded:
        nearest = forwarded.rsplit(",", maxsplit=1)[-1].strip()
        if nearest:
            return nearest
    return request.client.host if request.client else None


def client_context(request: Request) -> ClientContextDTO:
    """Describe the caller's device for the session it is about to open."""
    return ClientContextDTO(user_agent=request.headers.get(_USER_AGENT), ip_address=client_ip(request))
