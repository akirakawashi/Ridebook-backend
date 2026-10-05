"""Editable site-content errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class ContentVersionConflictError(ApplicationError):
    """Raised when content is saved over a version someone else already replaced."""

    error_code = ErrorCode.CONTENT_VERSION_CONFLICT
    message = "содержимое уже изменено в другом окне — обновите страницу и повторите"
    description = "Site content was saved over a version somebody else had already replaced."
