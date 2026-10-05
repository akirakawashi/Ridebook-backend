"""Use-case service for editable site content."""

from loguru import logger
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import record as record_audit
from backend.application.content.models import (
    SITE_CONTENT_KEY,
    SiteContentDTO,
    SiteContentResultDTO,
    SiteContentUpdateCommandDTO,
)
from backend.application.errors import ContentVersionConflictError, RequestInvalidError
from backend.application.types.enums import AuditAction, AuditTargetType
from backend.infrastructure.database.repositories import ContentRepository, MediaRepository

_MISSING_VERSION = 0


class ContentService:
    """Read and replace the content shown on the public site.

    Content is stored as one whole document rather than as independently saved fields: the
    dispatcher edits a page, not a database row, and a single save keeps the audit entry
    readable as a before/after of the page.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped database session."""
        self._session = session

    async def get(self) -> SiteContentResultDTO:
        """Return the saved content, or an empty result when nothing is saved yet."""
        block = await ContentRepository.get(self._session, SITE_CONTENT_KEY)
        if block is None:
            return SiteContentResultDTO(content=None, version=_MISSING_VERSION)
        return SiteContentResultDTO(
            content=self._parse(block.body, version=block.version), version=block.version
        )

    async def replace(self, command: SiteContentUpdateCommandDTO) -> SiteContentResultDTO:
        """Replace the whole document under optimistic concurrency and record an audit entry."""
        await MediaRepository.lock_references(self._session)
        block = await ContentRepository.get(self._session, SITE_CONTENT_KEY, for_update=True)
        current_version = block.version if block is not None else _MISSING_VERSION
        if current_version != command.expected_version:
            raise ContentVersionConflictError

        body = command.content.model_dump(mode="json")
        before = dict(block.body) if block is not None else None
        saved = (
            await ContentRepository.create_if_absent(self._session, block_key=SITE_CONTENT_KEY, body=body)
            if block is None
            else await ContentRepository.update(self._session, block, body=body)
        )
        if saved is None:
            # Somebody else wrote the first version between the read and this insert. Nothing
            # was locked, because there was no row to lock — and the version this request was
            # told to expect, zero, is no longer the version there is.
            raise ContentVersionConflictError
        await record_audit(
            self._session,
            action=AuditAction.CONTENT_UPDATED,
            target_type=AuditTargetType.CONTENT,
            target_id=SITE_CONTENT_KEY,
            before=before,
            after=command.content,
        )
        return SiteContentResultDTO(content=command.content, version=saved.version)

    @staticmethod
    def _parse(body: dict[str, object], *, version: int) -> SiteContentDTO | None:
        """Parse a stored body, treating a body that no longer fits the schema as missing.

        Saved content can only fall out of shape if the models changed under it. Failing the
        request would take the public page down over stale copy; returning ``None`` lets the
        frontend fall back to the copy shipped with the build while the log records the drift.
        """
        try:
            return SiteContentDTO.model_validate(body)
        except ValidationError, RequestInvalidError:
            logger.exception(f"Stored site content (version {version}) does not match the current schema")
            return None
