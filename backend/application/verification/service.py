"""The phone-verification handshake: send a code, take it back, hand out a proof.

Every rule about codes lives here — how often one may be sent, what a wrong entry costs, when
a proof stops being spendable — so that the whole policy can be read in one file. The store
underneath only keeps what it is told, with a deadline on it.

The proof this ends with is what the rest of the system will ask for. A booking will present
it instead of an email address, and the passenger's own page will present it instead of a
password: both questions are the same one, "is this number yours", and both are answered by
having confirmed it minutes ago.
"""

import hmac
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import NoReturn
from uuid import UUID, uuid4

from backend.application.errors import (
    VerificationAttemptsExhaustedError,
    VerificationCodeExpiredError,
    VerificationCodeInvalidError,
    VerificationPhoneInvalidError,
    VerificationSendLimitReachedError,
    VerificationTooSoonError,
)
from backend.application.types.constants import VERIFICATION_CODE_LENGTH
from backend.application.types.phones import format_phone, normalize_phone
from backend.application.verification.models import ConfirmedPhoneDTO, SentCodeDTO
from backend.application.verification.sms import SmsService
from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache import VerificationCacheService

_DIGEST_SEPARATOR = ":"


class VerificationService:
    """Prove that a phone number belongs to whoever is holding it."""

    def __init__(
        self,
        cache: VerificationCacheService,
        sms_service: SmsService,
        config: VerificationConfig,
    ) -> None:
        """Store the code store, the transport that delivers codes, and the timings."""
        self._cache = cache
        self._sms_service = sms_service
        self._config = config

    @staticmethod
    def _phone_key(phone: str) -> str:
        """Fold a typed number into the one form everything else compares."""
        key = normalize_phone(phone)
        if not key:
            raise VerificationPhoneInvalidError
        return key

    @staticmethod
    def _generate_code() -> str:
        """Draw a code, keeping its leading zeros.

        ``000123`` is as valid as any other draw, and formatting it as ``123`` would both
        shorten the search space and produce a code nobody can enter.
        """
        return f"{secrets.randbelow(10**VERIFICATION_CODE_LENGTH):0{VERIFICATION_CODE_LENGTH}d}"

    def _digest(self, phone: str, code: str) -> str:
        """Return what is stored in place of the code itself.

        Six digits are a search space of a million, so a plain hash would be readable by
        anyone who can dump the store — a rainbow table over the whole space builds in
        seconds. The keyed digest moves the secret out of the store, which is the only thing
        that makes reading it insufficient. The number is part of the message so one code
        cannot be replayed against a different phone.
        """
        message = f"{phone}{_DIGEST_SEPARATOR}{code}".encode()
        return hmac.new(self._config.secret.get_secret_value().encode(), message, sha256).hexdigest()

    async def send_code(self, phone: str) -> SentCodeDTO:
        """Send one verification code to a number, within its send limits."""
        key = self._phone_key(phone)

        wait_seconds = await self._cache.hold_send_slot(key)
        if wait_seconds is not None:
            raise VerificationTooSoonError(wait_seconds)

        sent_within_hour = await self._cache.record_send(key)
        if sent_within_hour > self._config.hourly_send_limit:
            raise VerificationSendLimitReachedError

        issued_at = datetime.now(UTC)
        code = self._generate_code()
        await self._cache.put_code(key, self._digest(key, code))

        # Delivery is what the passenger is waiting for, so a transport failure must leave no
        # trace: an unsent code that still holds the slot would cost them a minute for a
        # message that never existed. Unlike an email, there is no screen showing the same
        # thing anyway — this is the only way forward.
        try:
            await self._sms_service.send_verification_code(key, code)
        except Exception:
            await self._cache.take_code(key)
            await self._cache.release_send_slot(key)
            await self._cache.refund_send(key)
            raise

        return SentCodeDTO(
            expires_at=issued_at + timedelta(seconds=self._config.code_ttl_seconds),
            resend_available_at=issued_at + timedelta(seconds=self._config.resend_interval_seconds),
            # Only when the transport says the code may be shown: either it delivered
            # nothing, so there is no second holder to protect this from, or a developer is
            # checking a real send and asked to see both ends of it.
            code=code if self._sms_service.echoes_the_code else None,
        )

    async def confirm(self, phone: str, code: str) -> ConfirmedPhoneDTO:
        """Check an entered code and, when it matches, hand back a single-use proof."""
        key = self._phone_key(phone)

        stored = await self._cache.stored_digest(key)
        if stored is None:
            raise VerificationCodeExpiredError

        # Charged before the comparison, and that order is the whole of the protection: charged
        # after it, the budget would limit rounds of guessing rather than guesses, because
        # everything that read the digest before the first charge lands gets compared for free.
        attempts_left = self._config.max_attempts - await self._cache.charge_attempt(key)
        if attempts_left < 0:
            await self._refuse_spent_code(key)

        if not hmac.compare_digest(stored, self._digest(key, code)):
            if attempts_left == 0:
                await self._refuse_spent_code(key)
            raise VerificationCodeInvalidError(attempts_left)

        # The code is spent here, whether or not anything is booked with the proof — one
        # delivered message must not be confirmable twice. Taking it also decides who wins
        # when the same correct code arrives twice at once: only the caller that actually
        # removed the key gets a proof, the other is told what a late arrival is always told.
        if not await self._cache.take_code(key):
            raise VerificationCodeExpiredError

        verification_id = uuid4()
        await self._cache.put_confirmation(verification_id, key)
        return ConfirmedPhoneDTO(
            verification_id=verification_id,
            # Rendered rather than folded: `phone` means the same thing in every reply this API
            # gives — the number as a person reads it. The folded key is how this service
            # compares numbers, and nothing outside it has ever needed to.
            phone=format_phone(key),
            expires_at=datetime.now(UTC) + timedelta(seconds=self._config.confirmation_ttl_seconds),
        )

    async def _refuse_spent_code(self, phone_key: str) -> NoReturn:
        """Destroy a code whose guess budget is gone and refuse.

        Destroying it is what makes brute force a matter of the send limits rather than of
        patience: once the budget is spent the correct code stops working too, and only a new
        message can help.
        """
        await self._cache.take_code(phone_key)
        raise VerificationAttemptsExhaustedError

    async def confirmed_phone(self, verification_id: UUID) -> str | None:
        """Return the number a proof confirms, leaving the proof spendable.

        For callers that may still refuse: signing in with a number nobody has registered has
        to end in a question rather than a spent proof, or the passenger pays for giving their
        name by waiting out a new code.
        """
        return await self._cache.stored_confirmed_phone(verification_id)

    async def return_confirmed_phone(self, verification_id: UUID, phone_key: str) -> None:
        """Put a spent proof back, for work that took it and then did not happen.

        Spending is a `GETDEL` in Redis and knows nothing about the PostgreSQL transaction
        around it, so a caller that rolls back has taken something it did not use. The clock
        starts again from here, which is the generous side of the only two choices: the other
        is a passenger who proved their number and has to wait out a cooldown to prove it
        again, for a booking that was never made.
        """
        await self._cache.put_confirmation(verification_id, phone_key)

    async def take_confirmed_phone(self, verification_id: UUID) -> str | None:
        """Spend a proof and return the number it confirmed, or None if there is none.

        Single-use by construction: the store reads and deletes in one command, so two
        requests carrying the same id cannot both succeed.
        """
        return await self._cache.take_confirmed_phone(verification_id)
