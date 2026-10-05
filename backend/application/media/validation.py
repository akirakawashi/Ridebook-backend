"""What may be uploaded, decided by the bytes rather than by what the client claims.

A browser sends whatever content type it likes, and the file name is attacker-controlled
too. Everything here is therefore derived from the first bytes of the payload: the declared
type is only used to break ties between formats that share a signature.
"""

from backend.application.errors import MediaUnsupportedTypeError
from backend.application.media.models import MediaKind

JPEG = "image/jpeg"
PNG = "image/png"
WEBP = "image/webp"
PDF = "application/pdf"

_EXTENSIONS = {JPEG: "jpg", PNG: "png", WEBP: "webp", PDF: "pdf"}
_KINDS = {JPEG: MediaKind.IMAGE, PNG: MediaKind.IMAGE, WEBP: MediaKind.IMAGE, PDF: MediaKind.DOCUMENT}

ALLOWED_MEDIA_TYPES = frozenset(_EXTENSIONS)

_RIFF = b"RIFF"
_WEBP_FORM = b"WEBP"
_HEADER_BYTES = 12


def detect_media_type(data: bytes) -> str:
    """Return the media type implied by a payload's signature.

    Raises ``MediaUnsupportedTypeError`` when the bytes are not one of the allowed formats,
    including the case of a script-capable file renamed to look like a picture.
    """
    header = data[:_HEADER_BYTES]
    if header.startswith(b"\xff\xd8\xff"):
        return JPEG
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if header.startswith(_RIFF) and header[8:12] == _WEBP_FORM:
        return WEBP
    if header.startswith(b"%PDF-"):
        return PDF
    raise MediaUnsupportedTypeError


def media_kind(media_type: str) -> MediaKind:
    """Return what an allowed media type is used for."""
    return _KINDS[media_type]


def extension_for(media_type: str) -> str:
    """Return the stored-object extension for an allowed media type."""
    return _EXTENSIONS[media_type]
