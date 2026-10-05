"""Typed contracts for editable site content.

These models are the schema of the JSONB body stored in ``content_blocks``: nothing is
written that does not validate against them, so the pages consuming the content can trust
its shape without defensive checks.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.application.errors import RequestInvalidError
from backend.application.types.constants import (
    CONTENT_LINK_MAX_LENGTH,
    CONTENT_LIST_MAX_ITEMS,
    CONTENT_TEXT_MAX_LENGTH,
    CONTENT_TITLE_MAX_LENGTH,
)
from backend.application.types.links import page_link

SITE_CONTENT_KEY = "site"


class ContentIcon(StrEnum):
    """Icons the site content may reference.

    Deliberately a closed set shared by every slot: the frontend renders icons from a fixed
    sprite, so a value outside it would silently draw nothing.
    """

    BUS = "bus"
    SHIELD = "shield"
    TICKET = "ticket"
    CLOCK = "clock"
    USER = "user"
    PIN = "pin"
    PHONE = "phone"
    MAIL = "mail"


class ContentModel(BaseModel):
    """Strict immutable base for site-content contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


ShortText = Field(min_length=1, max_length=CONTENT_TITLE_MAX_LENGTH)
LongText = Field(min_length=1, max_length=CONTENT_TEXT_MAX_LENGTH)
ItemKey = Field(
    min_length=1, max_length=CONTENT_TITLE_MAX_LENGTH, description="Stable key used as a list key"
)
Link = Field(default=None, max_length=CONTENT_LINK_MAX_LENGTH)


class ContentHighlightDTO(ContentModel):
    """One short claim shown next to the introduction."""

    icon: ContentIcon
    title: str = ShortText
    text: str = ShortText


class ContentIntroDTO(ContentModel):
    """Opening block of the About page."""

    kicker: str = ShortText
    title: str = ShortText
    lead: str = LongText
    highlights: tuple[ContentHighlightDTO, ...] = Field(default=(), max_length=CONTENT_LIST_MAX_ITEMS)


class ContentHeroDTO(ContentModel):
    """First screen of the home page, above the trip search.

    The headline is split in two because the site renders its tail in the accent colour;
    keeping one string would make the editor spell out markup to get the same effect.
    """

    eyebrow: str = ShortText
    title: str = ShortText
    title_accent: str = Field(default="", max_length=CONTENT_TITLE_MAX_LENGTH)
    lead: str = LongText
    highlights: tuple[ContentHighlightDTO, ...] = Field(default=(), max_length=CONTENT_LIST_MAX_ITEMS)


DEFAULT_HERO = ContentHeroDTO(
    eyebrow="Билеты без касс и очередей",
    title="Между городами —",
    title_accent="без лишних шагов",
    lead="Выберите рейс, забронируйте места и оплатите картой или наличными водителю.",
    highlights=(
        ContentHighlightDTO(icon=ContentIcon.SHIELD, title="Без пароля", text="Вход по коду из СМС"),
        ContentHighlightDTO(icon=ContentIcon.TICKET, title="Быстро", text="Бронь за пару минут"),
    ),
)


class ContentContactDTO(ContentModel):
    """One contact line shown in the footer."""

    icon: ContentIcon
    label: str = ShortText
    value: str = ShortText
    href: str | None = Link

    _check_href = field_validator("href")(page_link)


class ContentDocumentDTO(ContentModel):
    """One legal document shown in the footer."""

    id: str = ItemKey
    title: str = ShortText
    description: str = LongText
    file: str | None = Link

    _check_file = field_validator("file")(page_link)


class SiteContentDTO(ContentModel):
    """The complete editable content of the public site.

    Neither the fleet nor the drivers live here: both have their own registries, where a
    bus also carries the capacity a trip inherits and a person carries the phone a passenger
    calls. A second copy in this document would mean entering each of them twice and letting
    the two drift apart — which is exactly what the driver list here used to do.

    ``hero`` carries a default on purpose: documents saved before the home page became
    editable have no such key, and without it every one of them would fail validation and
    the whole page would fall back to the copy shipped with the build.
    """

    hero: ContentHeroDTO = DEFAULT_HERO
    intro: ContentIntroDTO
    contacts: tuple[ContentContactDTO, ...] = Field(default=(), max_length=CONTENT_LIST_MAX_ITEMS)
    documents: tuple[ContentDocumentDTO, ...] = Field(default=(), max_length=CONTENT_LIST_MAX_ITEMS)
    legal_entity: str = Field(default="", max_length=CONTENT_TITLE_MAX_LENGTH)

    @model_validator(mode="after")
    def validate_unique_keys(self) -> "SiteContentDTO":
        """Require unique ids inside every list, so cards keep a stable identity."""
        for label, items in (("документов", self.documents),):
            keys = [item.id for item in items]
            if len(set(keys)) != len(keys):
                raise RequestInvalidError(message=f"идентификаторы в списке {label} должны быть уникальными")
        return self


class SiteContentResultDTO(ContentModel):
    """Current site content and the version a save must carry.

    ``content`` is ``None`` until the dispatcher saves for the first time; the frontend then
    falls back to the copy shipped with the build, so a fresh database still renders a page.
    """

    content: SiteContentDTO | None
    version: int


class SiteContentUpdateCommandDTO(ContentModel):
    """Whole-content replacement guarded by optimistic concurrency."""

    expected_version: int = Field(ge=0, description="Version the editor loaded; 0 when nothing is saved yet")
    content: SiteContentDTO
