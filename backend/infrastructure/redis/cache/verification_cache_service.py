"""The Redis half of the phone-verification handshake: five keys, all of them temporary.

Every key here expires on its own, and that is the reason this state is not a table. A code
is worthless four minutes after it was read out of an SMS, a cooldown means nothing once it
has passed, and a confirmation that nobody spent should disappear rather than wait around to
be found. Expiry is the behaviour, not the cleanup.

This service stores and reports; it decides nothing. Whether five sends in an hour is too
many, and what a wrong code costs, is written in `application.verification.service` where a
reader can see the whole rule in one place.
"""

from uuid import UUID

from redis.asyncio import Redis

from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache.keyspace import CacheKeyspace

VERIFICATION_CACHE = CacheKeyspace.from_prefix("verify")
COOLDOWN_CACHE = VERIFICATION_CACHE.scope("cooldown")
HOURLY_CACHE = VERIFICATION_CACHE.scope("hour")
CODE_CACHE = VERIFICATION_CACHE.scope("code")
ATTEMPTS_CACHE = VERIFICATION_CACHE.scope("attempts")
CONFIRMATION_CACHE = VERIFICATION_CACHE.scope("confirmation")

PHONE_TEMPLATE = "{phone}"
CONFIRMATION_TEMPLATE = "{verification_id}"

HOUR_SECONDS = 3600
#: Reported when a cooldown key expires between claiming it and asking how long it has left.
MINIMUM_REPORTED_WAIT_SECONDS = 1


def _decoded(value: str | bytes | None) -> str | None:
    """Return a stored value as text.

    The client is opened with ``decode_responses=True``, so this only ever passes strings
    through — but redis-py types every read as possibly bytes, and silently returning those
    would make a digest comparison fail in a way no test would explain.
    """
    return value.decode() if isinstance(value, bytes) else value


class VerificationCacheService:
    """Keep the codes, counters and confirmations of one phone-verification flow."""

    def __init__(self, redis: Redis, config: VerificationConfig) -> None:
        """Store the Redis client and the timings every key is written with."""
        self._redis = redis
        self._config = config

    @staticmethod
    def _cooldown_key(phone: str) -> str:
        """Build the key that holds the pause between two sends to one number."""
        return COOLDOWN_CACHE.key(PHONE_TEMPLATE, phone=phone)

    @staticmethod
    def _hourly_key(phone: str) -> str:
        """Build the key that counts sends to one number within the current hour window."""
        return HOURLY_CACHE.key(PHONE_TEMPLATE, phone=phone)

    @staticmethod
    def _code_key(phone: str) -> str:
        """Build the key that holds the digest of the code in flight."""
        return CODE_CACHE.key(PHONE_TEMPLATE, phone=phone)

    @staticmethod
    def _attempts_key(phone: str) -> str:
        """Build the key that counts guesses charged against the code in flight."""
        return ATTEMPTS_CACHE.key(PHONE_TEMPLATE, phone=phone)

    @staticmethod
    def _confirmation_key(verification_id: UUID) -> str:
        """Build the key that proves one phone was confirmed."""
        return CONFIRMATION_CACHE.key(CONFIRMATION_TEMPLATE, verification_id=verification_id)

    async def _count_within_window(self, key: str, window_seconds: int) -> int:
        """Increment a windowed counter and return its new value.

        ``EXPIRE ... NX`` sets the deadline only when the key has none, so the window is
        anchored to the first event in it. Without ``NX`` every increment would push the
        deadline forward and a number under steady pressure would never leave its window.
        """
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            counted, _ = await pipe.execute()
        return int(counted)

    async def hold_send_slot(self, phone: str) -> int | None:
        """Claim the right to send one code, or report the seconds until the next attempt.

        A single ``SET NX`` decides the winner, so several requests arriving together — from
        an impatient tap or from two workers — produce exactly one message.
        """
        key = self._cooldown_key(phone)
        held = await self._redis.set(key, "1", ex=self._config.resend_interval_seconds, nx=True)
        if held:
            return None
        return max(await self._redis.ttl(key), MINIMUM_REPORTED_WAIT_SECONDS)

    async def release_send_slot(self, phone: str) -> None:
        """Give the slot back, for a send that was claimed but never went out."""
        await self._redis.delete(self._cooldown_key(phone))

    async def record_send(self, phone: str) -> int:
        """Count one send and return how many this number has had in the current hour."""
        return await self._count_within_window(self._hourly_key(phone), HOUR_SECONDS)

    async def refund_send(self, phone: str) -> None:
        """Take back a counted send that never left, so a broken transport costs no allowance.

        Dropping a counter that reaches zero or below covers the one interleaving that can
        make this wrong: if the hour window expired between counting and refunding, the
        decrement would otherwise recreate the key at -1 with no deadline at all.
        """
        key = self._hourly_key(phone)
        if await self._redis.decr(key) <= 0:
            await self._redis.delete(key)

    async def put_code(self, phone: str, digest: str) -> None:
        """Store the digest of a fresh code and give it a clean attempt budget.

        Both keys move together inside one transaction: a code that arrived with the previous
        attempt counter still attached would be born already half spent.
        """
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(self._code_key(phone), digest, ex=self._config.code_ttl_seconds)
            pipe.delete(self._attempts_key(phone))
            await pipe.execute()

    async def stored_digest(self, phone: str) -> str | None:
        """Return the digest of the code in flight, or None once it is gone."""
        return _decoded(await self._redis.get(self._code_key(phone)))

    async def charge_attempt(self, phone: str) -> int:
        """Charge one guess against the code in flight and return its number in the budget.

        ``INCR`` hands every caller a different number even when they arrive together, which is
        what lets the caller refuse a guess before comparing it.

        The counter carries the code's own lifetime, so a number that was left alone starts
        from zero with its next code rather than inheriting yesterday's mistakes.
        """
        return await self._count_within_window(self._attempts_key(phone), self._config.code_ttl_seconds)

    async def take_code(self, phone: str) -> bool:
        """Destroy the code in flight and report whether it was still there.

        The answer is what settles a race between two correct entries of the same code: Redis
        deletes a key for exactly one caller, so exactly one of them can be told it won. A
        caller that is only cleaning up may ignore it.

        The attempt counter is left behind on purpose: clearing it here would hand a fresh
        budget to every guess still in flight behind this call. The next code clears it
        (`put_code`), and that is the only moment a new budget is owed.
        """
        return bool(await self._redis.delete(self._code_key(phone)))

    async def put_confirmation(self, verification_id: UUID, phone: str) -> None:
        """Remember that this number was confirmed, for as long as the proof is spendable."""
        await self._redis.set(
            self._confirmation_key(verification_id),
            phone,
            ex=self._config.confirmation_ttl_seconds,
        )

    async def stored_confirmed_phone(self, verification_id: UUID) -> str | None:
        """Return the number a proof confirms without consuming the proof.

        Reading and spending are separate because one caller has to decide whether it is going
        to spend at all: signing in with an unknown number has to refuse and leave the proof
        alive, so that the same one still works when the passenger comes back with their name.
        """
        return _decoded(await self._redis.get(self._confirmation_key(verification_id)))

    async def take_confirmed_phone(self, verification_id: UUID) -> str | None:
        """Return the confirmed number and consume the proof, or None if there is none.

        Named for what it hands back rather than for the key it removes, so it reads as the
        spending twin of `stored_confirmed_phone` — the two differ in cost, not in answer.

        ``GETDEL`` reads and deletes in one command, which is what makes the proof single-use
        under concurrency: two requests carrying the same id cannot both walk away with a
        number.
        """
        return _decoded(await self._redis.getdel(self._confirmation_key(verification_id)))
