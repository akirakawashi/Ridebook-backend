"""Which links this site is allowed to render.

Every link stored here is later put into an `href` or a `src` by the frontend, so the check
is a security rule rather than a formatting one: a `javascript:` or a `data:` value would
execute in the visitor's browser the moment the page draws it.

One module for the same reason `naming` and `phones` are one module: the rule is answered
identically for a footer link, a driver's portrait and a vehicle's gallery, and three copies
of it are three chances for one to be forgotten. They differ only in which schemes make
sense — a portrait that is a `tel:` number is a mistake, not a photo — so the difference is
two named entry points over one check, not two checks.
"""

from backend.application.errors import RequestInvalidError

_PAGE_PREFIXES = ("/", "https://", "http://", "mailto:", "tel:")
_MEDIA_PREFIXES = ("/", "https://", "http://")

_PAGE_MESSAGE = "ссылка должна начинаться с /, http(s)://, mailto: или tel:"
_MEDIA_MESSAGE = "ссылка на фото должна начинаться с / или http(s)://"


def _checked(value: str | None, prefixes: tuple[str, ...], message: str) -> str | None:
    """Return the trimmed link, or None when there is none to store."""
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if not normalized.startswith(prefixes):
        raise RequestInvalidError(message=message)
    return normalized


def page_link(value: str | None) -> str | None:
    """Return a link the site may put in editable content, blanks included as None.

    Wider than `media_link`: a footer contact is a phone number or an address as often as it
    is a page, so `mailto:` and `tel:` belong here and nowhere else.
    """
    return _checked(value, _PAGE_PREFIXES, _PAGE_MESSAGE)


def media_link(value: str | None) -> str | None:
    """Return a link the site may load as an image, blanks included as None.

    Normally one of our own `/api/v1/media/...` paths; an absolute URL is allowed because a
    carrier may already host its photos somewhere.
    """
    return _checked(value, _MEDIA_PREFIXES, _MEDIA_MESSAGE)
