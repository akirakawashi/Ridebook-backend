"""Phone-verification application errors.

These say plainly what went wrong. There is nothing to conceal at this stage: a code is sent
to any number that asks, before anyone is a passenger, so telling someone that their code
expired reveals nothing about who is registered here. The rule changes only where an answer
would depend on whether an account exists.
"""

from backend.application.errors.base import ApplicationError, ErrorCode


class SmsProviderNotConfiguredError(ApplicationError):
    """Raised when a code has to be sent while no SMS transport is configured.

    Loud on purpose: without a code there is no way to book at all, so silently doing
    nothing would look like a broken form rather than an unconfigured deployment.
    """

    error_code = ErrorCode.SMS_PROVIDER_NOT_CONFIGURED
    message = "отправка кода недоступна"
    description = "No SMS transport is configured, so a code cannot be sent."


class SmsDeliveryFailedError(ApplicationError):
    """Raised when the provider was reached but refused or failed to take the message.

    Separate from `SmsProviderNotConfiguredError` because the two ask different people for
    different things: that one means nobody wired the transport up, this one means the
    transport is wired and the gateway said no — out of money, a rejected signature, a
    number it will not take. The passenger reads the same "try again" either way, so the
    reason stays in the log rather than in the message: it names our account, not their
    number, and nothing they can do follows from it.
    """

    error_code = ErrorCode.SMS_DELIVERY_FAILED
    message = "не удалось отправить код, попробуйте ещё раз"
    description = "The SMS provider was reached but did not accept the message."


class VerificationPhoneInvalidError(ApplicationError):
    """Raised when the number cannot be dialled and therefore cannot receive anything."""

    error_code = ErrorCode.VERIFICATION_PHONE_INVALID
    message = "телефон должен быть российским номером: +7, 8 или десять цифр"
    description = "The number cannot be dialled and therefore cannot receive a code."


class VerificationTooSoonError(ApplicationError):
    """Raised when a new code is asked for before the pause between sends has passed."""

    error_code = ErrorCode.VERIFICATION_TOO_SOON
    message = "код уже отправлен, подождите перед повторной отправкой"
    description = "The pause between two codes to this number has not passed yet."

    def __init__(self, retry_after_seconds: int | None = None) -> None:
        """Name the wait when it is known; the default keeps the class usable as an example."""
        if retry_after_seconds is None:
            super().__init__()
            return
        super().__init__(message=f"код уже отправлен, повторить можно через {retry_after_seconds} с")


class VerificationSendLimitReachedError(ApplicationError):
    """Raised when one number has already received its hourly allowance of codes."""

    error_code = ErrorCode.VERIFICATION_SEND_LIMIT_REACHED
    message = "на этот номер отправлено слишком много кодов, попробуйте через час"
    description = "This number has used up its hourly allowance of codes."


class VerificationCodeExpiredError(ApplicationError):
    """Raised when there is no code in flight for this number any more.

    One error covers three endings — the code timed out, it was already used, or the attempts
    ran out — because from the caller's side they are the same situation: ask for a new one.
    """

    error_code = ErrorCode.VERIFICATION_CODE_EXPIRED
    message = "код устарел, запросите новый"
    description = "There is no code in flight for this number any more."


class VerificationCodeInvalidError(ApplicationError):
    """Raised when the entered code does not match the one that was sent."""

    error_code = ErrorCode.VERIFICATION_CODE_INVALID
    message = "неверный код"
    description = "The entered code does not match the one that was sent."

    def __init__(self, attempts_left: int | None = None) -> None:
        """Say how many tries remain when it is known, so nobody is surprised by the cut-off."""
        if attempts_left is None:
            super().__init__()
            return
        super().__init__(message=f"неверный код, осталось попыток: {attempts_left}")


class VerificationAttemptsExhaustedError(ApplicationError):
    """Raised when the last allowed attempt against a code was spent.

    The code is destroyed at this point rather than left to live out its TTL: guessing must
    cost a new send, which is what the send limits are there to make expensive.
    """

    error_code = ErrorCode.VERIFICATION_ATTEMPTS_EXHAUSTED
    message = "слишком много неверных попыток, запросите новый код"
    description = "The last attempt allowed against this code was spent."
