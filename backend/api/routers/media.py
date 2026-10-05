"""Uploaded-media endpoints: dispatcher uploads, public delivery."""

from http import HTTPStatus
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response

from backend.api.dependencies.dispatcher import require_dispatcher
from backend.api.error_responses import build_error_responses
from backend.application.errors import (
    DispatcherForbiddenError,
    DispatcherUnauthorizedError,
    MediaInUseError,
    MediaNotFoundError,
    MediaStorageUnavailableError,
    MediaTooLargeError,
    MediaUnsupportedTypeError,
)
from backend.application.media import ALLOWED_MEDIA_TYPES, MediaListResultDTO, MediaRecordDTO, MediaService
from backend.config.media import MediaConfig

router = APIRouter(route_class=DishkaRoute, tags=["media"])

_dispatcher_auth_errors = (DispatcherUnauthorizedError, DispatcherForbiddenError)
_upload_errors = build_error_responses(
    *_dispatcher_auth_errors,
    MediaTooLargeError,
    MediaUnsupportedTypeError,
    MediaStorageUnavailableError,
)
_delete_errors = build_error_responses(
    *_dispatcher_auth_errors,
    MediaNotFoundError,
    MediaInUseError,
    MediaStorageUnavailableError,
)
_content_errors = build_error_responses(MediaNotFoundError, MediaStorageUnavailableError)

_UPLOAD_DESCRIPTION = f"One file of: {', '.join(sorted(ALLOWED_MEDIA_TYPES))}"


def _shown_inline(file_name: str) -> str:
    """Show the file in the page, and name it what the dispatcher named it.

    Without a name the browser falls back to the last part of the address, so a licence scan
    saved from the page lands on disk as a UUID. The name is already stripped of anything but
    letters, digits and « .()-» when it is stored.

    `filename*` rather than `filename`: the plain form is limited to ASCII, and the names here
    are Russian. Percent-encoded UTF-8 is what RFC 6266 asks for, and what every browser that
    is not from 2010 reads.
    """
    return f"inline; filename*=UTF-8''{quote(file_name, safe='')}"


@router.get(
    "/media/{media_id}",
    responses=_content_errors,
    summary="Serve one stored file",
    response_class=Response,
)
async def get_media(
    media_id: UUID, service: FromDishka[MediaService], config: FromDishka[MediaConfig]
) -> Response:
    """Stream one stored file.

    Public on purpose: these are the photos and documents shown on the site. The id is a
    random UUID and never changes content, so the response is cached aggressively.
    """
    content = await service.get_content(media_id)
    return Response(
        content=content.data,
        media_type=content.media_type,
        headers={
            "Cache-Control": f"public, max-age={config.cache_max_age_seconds}, immutable",
            "Content-Disposition": _shown_inline(content.file_name),
        },
    )


@router.get(
    "/admin/media",
    response_model=MediaListResultDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=build_error_responses(*_dispatcher_auth_errors),
    summary="List uploaded files (dispatcher)",
)
async def list_media(service: FromDishka[MediaService]) -> MediaListResultDTO:
    """Return every uploaded file, newest first."""
    return await service.list_all()


@router.post(
    "/admin/media",
    response_model=MediaRecordDTO,
    dependencies=[Depends(require_dispatcher)],
    responses=_upload_errors,
    summary="Upload a file (dispatcher)",
)
async def upload_media(
    service: FromDishka[MediaService],
    file: Annotated[UploadFile, File(description=_UPLOAD_DESCRIPTION)],
) -> MediaRecordDTO:
    """Store one photo or document and return the URL to use in site content."""
    return await service.upload(file_name=file.filename or "", data=await file.read())


@router.delete(
    "/admin/media/{media_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(require_dispatcher)],
    responses=_delete_errors,
    summary="Delete a file (dispatcher)",
)
async def delete_media(media_id: UUID, service: FromDishka[MediaService]) -> None:
    """Delete one stored file that site content no longer references."""
    await service.delete(media_id)
