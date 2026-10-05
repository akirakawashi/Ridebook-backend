"""The port for sending a one-time code to a phone (owned by the application layer).

The application depends on this port, not on any transport: `API_SMS_MODE` chooses between
the implementations in `infrastructure.sms`, which is what earns a port here at all. The use
cases never learn whether a code went to a paid A2P queue or to the development log.

The port is deliberately narrow: one method, one message. A code is the only thing this
system ever sends by SMS, and a general "send any text" port would invite a second kind of
message that nobody budgeted for — every message here costs money.
"""

from typing import Protocol


class SmsService(Protocol):
    """Adapter that delivers a verification code to a phone number."""

    #: Whether this transport allows the code to be shown to whoever asked for it.
    #:
    #: True in two situations, and they are not the same one. A transport that delivers
    #: nothing — the console — has no secret to keep: the code reaches no handset, so
    #: refusing to echo it would only hide it from the one person who can use it. A transport
    #: that really delivers may still be asked to echo while it is being checked out, and
    #: that is a hole knowingly held open for as long as the check lasts, not a property of
    #: the transport.
    #:
    #: Declared by the adapter rather than read from a config flag in the use case, so that
    #: the use case still does not learn which transport it got, only whether it may show
    #: what it just sent. An adapter that neither delivers nor echoes leaves it False.
    echoes_the_code: bool

    async def send_verification_code(self, phone: str, code: str) -> None:
        """Deliver ``code`` to ``phone``.

        ``phone`` arrives in the comparison form produced by `types.phones.normalize_phone`
        (``+7XXXXXXXXXX``), so an adapter never has to guess how the passenger typed it.
        """
