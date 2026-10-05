"""FastAPI application composition root."""

import sys
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import TextIO, cast

from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from loguru import logger

from backend.api.error_responses import build_error_responses, get_error_status_code, request_invalid
from backend.api.middleware.infrastructure import InfrastructureErrorBoundaryMiddleware
from backend.api.routers.audit import router as audit_router
from backend.api.routers.bookings import router as bookings_router
from backend.api.routers.content import router as content_router
from backend.api.routers.dictionary import router as dictionary_router
from backend.api.routers.drivers import router as drivers_router
from backend.api.routers.health import router as health_router
from backend.api.routers.media import router as media_router
from backend.api.routers.routes import router as routes_router
from backend.api.routers.sessions import router as sessions_router
from backend.api.routers.trips import router as trips_router
from backend.api.routers.vehicles import router as vehicles_router
from backend.api.routers.verification import router as verification_router
from backend.application.errors import ApplicationError, RequestInvalidError
from backend.config.api import ApiConfig
from backend.di.container import build_container
from backend.di.startup import initialize_app_resources


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Warm up DI-managed resources and close the container on shutdown."""
    container = app.state.dishka_container
    try:
        await initialize_app_resources(container)
        yield
    finally:
        await container.close()


async def app_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Serialize application errors into the common JSON error envelope."""
    error = cast("ApplicationError", exc)
    return JSONResponse(status_code=get_error_status_code(error), content=error.to_response())


async def request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    """Answer a body pydantic refused in the same envelope as everything else.

    Without this the API speaks two formats: its own for every error a use case raises, and
    FastAPI's `{"detail": [...]}` for every rule written into a request model. A client parses
    one of them, so all the rules spelled out in those models — and they are spelled out in
    Russian, for the dispatcher — arrived as «Проверьте введённые данные» and nothing else.
    """
    return await app_exception_handler(request, request_invalid(cast("RequestValidationError", exc).errors()))


def setup_logging(sink: TextIO | Callable[[str], None] = sys.stderr) -> None:
    """Replace loguru's handler with one that prints tracebacks without their values.

    Loguru's default is ``diagnose=True``, which appends the values behind the names on every
    source line of a traceback — every frame it passed through, not just the one that raised.
    That turns an infrastructure hiccup into a dump of whatever the stack was holding: the
    database DSN with its password in it, the dispatcher password the request arrived with,
    the code somebody just typed. Reproduced on this project's own dependencies, one refused
    database connection printed the database password five times in a single record.

    ``backtrace`` stays on. It extends the trace past the frame that caught the error, which
    is worth two lines of stack and prints no values at all: the leak is ``diagnose`` alone.
    """
    logger.remove()
    logger.add(sink, diagnose=False)


def setup_cors(app: FastAPI, api_config: ApiConfig) -> None:
    """Enable permissive CORS for the local frontend during development."""
    if not api_config.dev_mode:
        return
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def include_routers(app: FastAPI, api_config: ApiConfig) -> None:
    """Attach HTTP routers to the FastAPI app."""
    app.include_router(trips_router, prefix=api_config.path)
    app.include_router(bookings_router, prefix=api_config.path)
    app.include_router(verification_router, prefix=api_config.path)
    app.include_router(sessions_router, prefix=api_config.path)
    app.include_router(content_router, prefix=api_config.path)
    app.include_router(dictionary_router, prefix=api_config.path)
    app.include_router(media_router, prefix=api_config.path)
    app.include_router(routes_router, prefix=api_config.path)
    app.include_router(vehicles_router, prefix=api_config.path)
    app.include_router(drivers_router, prefix=api_config.path)
    app.include_router(audit_router, prefix=api_config.path)
    app.include_router(health_router)


def create_app() -> FastAPI:
    """Create the FastAPI app, DI container, middleware, exception handlers, and routes."""
    setup_logging()
    api_config = ApiConfig()
    container = build_container(api_config)
    app = FastAPI(
        title="Ridebook API",
        version="0.1.0",
        lifespan=lifespan,
        # Documented on every route rather than per router: a request model is read on all of
        # them, so this is the one answer no endpoint can avoid being able to give.
        responses=build_error_responses(RequestInvalidError),
    )

    setup_dishka(container, app)
    setup_cors(app, api_config)
    app.add_middleware(InfrastructureErrorBoundaryMiddleware)
    app.add_exception_handler(ApplicationError, app_exception_handler)
    app.add_exception_handler(RequestValidationError, request_validation_handler)
    include_routers(app, api_config)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, loop="uvloop", http="httptools")
