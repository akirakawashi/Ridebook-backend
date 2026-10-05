"""Uploaded-media errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class MediaNotFoundError(ApplicationError):
    """Raised when a stored object is requested by an id that does not exist."""

    error_code = ErrorCode.MEDIA_NOT_FOUND
    message = "файл не найден"
    description = "No stored file answers to this id."


class MediaTooLargeError(ApplicationError):
    """Raised when an upload exceeds the configured size limit."""

    error_code = ErrorCode.MEDIA_TOO_LARGE
    message = "файл слишком большой"
    description = "The upload is larger than this service accepts."


class MediaUnsupportedTypeError(ApplicationError):
    """Raised when an upload is not one of the allowed image or document types."""

    error_code = ErrorCode.MEDIA_UNSUPPORTED_TYPE
    message = "такой тип файла загрузить нельзя"
    description = "The upload is not one of the accepted image or document types."


class MediaInUseError(ApplicationError):
    """Raised when deleting a file that site content still points at."""

    error_code = ErrorCode.MEDIA_IN_USE
    message = "файл используется на сайте — сначала уберите ссылку на него"
    description = "Site content still points at this file, so it cannot be deleted."


class MediaStorageUnavailableError(ApplicationError):
    """Raised when the object storage cannot be reached."""

    error_code = ErrorCode.MEDIA_STORAGE_UNAVAILABLE
    message = "хранилище файлов временно недоступно"
    description = "The object storage could not be reached."
