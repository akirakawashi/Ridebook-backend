"""Passenger identity errors."""

from backend.application.errors.base import ApplicationError, ErrorCode


class CustomerUnauthorizedError(ApplicationError):
    """Raised when a request that must know who is asking has no usable session.

    One error covers every ending — no token, a token that never existed, one that expired,
    one that was signed out — because they are the same situation from the caller's side:
    sign in again. Separating them would only tell whoever is guessing which guesses landed.
    """

    error_code = ErrorCode.CUSTOMER_UNAUTHORIZED
    message = "требуется вход в личный кабинет"
    description = "The request carries no usable passenger session."


class CustomerNotRegisteredError(ApplicationError):
    """Raised when a confirmed number has no account yet and no name was given to open one.

    Not a refusal so much as a question: the proof of the phone is deliberately left unspent,
    so the client can ask the passenger for their name and come back with the same one.
    """

    error_code = ErrorCode.CUSTOMER_NOT_REGISTERED
    message = "этот номер ещё не зарегистрирован — укажите фамилию, имя и отчество"
    description = "The confirmed number has no account yet, and no name was given to open one."
