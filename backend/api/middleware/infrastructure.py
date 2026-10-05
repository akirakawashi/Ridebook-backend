"""Outer HTTP boundary that converts infrastructure failures into 503 responses."""

from http import HTTPStatus

from fastapi.responses import JSONResponse
from loguru import logger
from redis.exceptions import RedisError
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.application.errors import (
    ApplicationError,
    InfrastructureDatabaseUnavailableError,
    InfrastructureRedisUnavailableError,
    is_database_unavailable,
)


def _unavailable(error: ApplicationError) -> JSONResponse:
    """Serialize an infrastructure error into the common envelope with a 503."""
    return JSONResponse(status_code=HTTPStatus.SERVICE_UNAVAILABLE, content=error.to_response())


class InfrastructureErrorBoundaryMiddleware:
    """Translate request-scoped connectivity failures into a stable 503 envelope.

    The two branches cannot be confused for each other: redis-py wraps socket failures into
    its own ``RedisError`` hierarchy, which shares no ancestor with what the database branch
    matches. So an unreachable cache is never reported as an unreachable database, and the
    passenger is told which of the two is down.

    What counts as the database being down is not decided here — `is_database_unavailable`
    decides it for the session lifecycle too, and a rule written twice is a rule that will
    eventually disagree with itself. Everything it does not claim leaves as a 500: a violated
    constraint is this service's defect, and calling it an outage hides it from whoever could
    fix it.

    Plain ASGI rather than `BaseHTTPMiddleware`: the latter runs the whole application in a
    task group of its own and pumps every response body back through a memory stream, which is
    a queue and a task per request bought for nothing — this boundary reads no body and
    rewrites no response, it only answers instead of one that never came.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Store the application this boundary wraps."""
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a failed request with a 503, and let everything else pass through."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        try:
            await self._app(scope, receive, send)
        except RedisError:
            # First on purpose: redis-py's own ConnectionError and TimeoutError shadow the
            # builtins of those names, and matching the builtins first would send a cache
            # outage to the database branch.
            logger.exception("Redis error while handling request")
            await _unavailable(InfrastructureRedisUnavailableError())(scope, receive, send)
        except Exception as error:
            if not is_database_unavailable(error):
                raise
            logger.exception("Infrastructure error while handling request")
            await _unavailable(InfrastructureDatabaseUnavailableError())(scope, receive, send)
