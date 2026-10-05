"""Console and disabled implementations of the verification-code port.

The transport that really delivers lives next door in `provider`. These two are what runs
when nothing should leave the process: the console prints the code, the disabled one refuses
to pretend it sent anything.
"""

from loguru import logger

from backend.application.errors import SmsProviderNotConfiguredError
from backend.application.verification.sms import SmsService


class ConsoleSmsService(SmsService):
    """Development transport: writes the code to the log instead of sending it.

    Still the default, and still an openly accepted hole: whoever can read the log can take
    over any phone number, and `echoes_the_code` hands it to whoever asked without reading
    anything. The deployed host runs on this until there is a provider account — a decision,
    not an accident, and one that makes the host as open as its code echo. The warning below
    and the one the deploy gate prints exist to keep that a choice rather than a default.
    """

    #: Nothing was sent anywhere, so the code is not a secret from whoever asked for it.
    echoes_the_code = True

    async def send_verification_code(self, phone: str, code: str) -> None:
        """Log the code that would have been sent."""
        logger.warning("[sms/console] код виден в логе — так можно только в разработке")
        logger.info("[sms/console] to={} code={}", phone, code)


class DisabledSmsService(SmsService):
    """Transport used when no provider is configured: refuses loudly."""

    #: Never read: this adapter raises instead of returning, so there is never a code to
    #: show. False is still the honest answer — refusing to send is not a reason to reveal.
    echoes_the_code = False

    async def send_verification_code(self, phone: str, code: str) -> None:
        """Refuse to send, because there is nothing to send through."""
        del phone, code
        raise SmsProviderNotConfiguredError
