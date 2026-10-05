"""City and stop dictionary errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class CityNotFoundError(ApplicationError):
    """Raised when a stop is added to a city that does not exist."""

    error_code = ErrorCode.CITY_NOT_FOUND
    message = "город не найден"
    description = "No city answers to this id."


class StopNotFoundError(ApplicationError):
    """Raised when a stop is addressed by an id its city does not hold."""

    error_code = ErrorCode.STOP_NOT_FOUND
    message = "остановка не найдена"
    description = "No stop of this city answers to this id."


class DictionaryEntryExistsError(ApplicationError):
    """Raised when a dictionary entry with the same name already exists."""

    error_code = ErrorCode.DICTIONARY_ENTRY_EXISTS
    message = "такая запись уже есть в справочнике"
    description = "The dictionary already holds an entry under this name."


class DictionaryEntryInUseError(ApplicationError):
    """Raised when deleting a city or stop some trip or route still stands on.

    Deletion here is for clearing typos, not for rewriting history: a run already sold
    from «Симферополь (Ашан)» has to keep pointing at a real dictionary entry, which is
    also what the ``ON DELETE RESTRICT`` on both tables enforces underneath.
    """

    error_code = ErrorCode.DICTIONARY_ENTRY_IN_USE
    message = "запись используется — сначала уберите её из рейсов и маршрутов"
    description = "Trips or routes still stand on this entry, so it cannot be deleted."
