"""Signing a passenger in, and recognising them on every request afterwards.

A session here is a row and a random string, not a signed document. That is the whole design:
the only way to be signed in is to be in this table, so signing somebody out is a `DELETE` that
takes effect on the next request rather than a token that stays valid until it expires.
"""

import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.customers import CustomerService
from backend.application.customers.models import CustomerNameDTO
from backend.application.errors import (
    CustomerNotRegisteredError,
    CustomerUnauthorizedError,
    VerificationCodeExpiredError,
)
from backend.application.sessions.models import ClientContextDTO, CustomerProfileDTO, SessionOpenedDTO
from backend.application.types.naming import full_name
from backend.application.types.phones import format_phone
from backend.application.verification import VerificationService
from backend.config.session import SessionConfig
from backend.infrastructure.database.repositories import CustomerSessionRepository
from backend.infrastructure.database.session import commit_now
from backend.infrastructure.database.tables import Customer, CustomerSession

#: Bytes of randomness behind one session token. 32 of them are past any brute force, and the
#: table is unique on the digest, so a collision would be refused rather than shared.
TOKEN_BYTES = 32


def _profile(customer: Customer) -> CustomerProfileDTO:
    """Describe an account the way its owner's page shows it."""
    return CustomerProfileDTO(
        customer_id=customer.customer_id,
        last_name=customer.last_name,
        first_name=customer.first_name,
        middle_name=customer.middle_name,
        full_name=full_name(customer.last_name, customer.first_name, customer.middle_name),
        phone=format_phone(customer.phone_key),
        created_at=customer.created_at,
    )


class CustomerSessionService:
    """Open, recognise and close the sessions a passenger is signed in with."""

    def __init__(
        self,
        session: AsyncSession,
        customer_service: CustomerService,
        verification_service: VerificationService,
        config: SessionConfig,
    ) -> None:
        """Store the request-scoped session, the collaborators and the lifetime settings."""
        self._session = session
        self._customer_service = customer_service
        self._verification_service = verification_service
        self._config = config

    @staticmethod
    def _digest(token: str) -> str:
        """Return what the table stores in place of a token."""
        return sha256(token.encode()).hexdigest()

    async def open(
        self,
        verification_id: UUID,
        name: CustomerNameDTO | None,
        client: ClientContextDTO,
    ) -> SessionOpenedDTO:
        """Sign in the number a proof confirmed, opening an account for it if asked to."""
        phone_key = await self._verification_service.confirmed_phone(verification_id)
        if phone_key is None:
            raise VerificationCodeExpiredError

        existing = await self._customer_service.get_by_phone(phone_key)
        if existing is None and name is None:
            # Refused before the proof is touched, so the client can ask for a name and come
            # back with this very same verification_id.
            raise CustomerNotRegisteredError

        # Spending it here also settles two sign-ins racing on one proof: only the request that
        # actually removed the key may go on to hold a session.
        if await self._verification_service.take_confirmed_phone(verification_id) is None:
            raise VerificationCodeExpiredError

        customer = existing if existing is not None else await self._register(phone_key, name)

        now = datetime.now(UTC)
        await CustomerSessionRepository.delete_expired_for_customer(
            self._session, customer.customer_id, now=now
        )

        token = secrets.token_urlsafe(TOKEN_BYTES)
        expires_at = now + timedelta(days=self._config.ttl_days)
        await CustomerSessionRepository.create(
            self._session,
            customer_id=customer.customer_id,
            token_hash=self._digest(token),
            expires_at=expires_at,
            user_agent=client.user_agent,
            ip_address=client.ip_address,
        )
        # Committed before the token leaves: the request's own commit happens after the
        # response has gone, where a failure can be told to nobody. The passenger would be
        # holding a token for a session that was never written, and the proof they spent to
        # get it is gone — Redis does not roll back with PostgreSQL.
        await commit_now(self._session)
        return SessionOpenedDTO(token=token, expires_at=expires_at, customer=_profile(customer))

    async def _register(self, phone_key: str, name: CustomerNameDTO | None) -> Customer:
        """Open the account this number is signing in with for the first time.

        The missing-name case is already refused above, before the proof is spent — it cannot
        be refused here, where spending has happened. This check exists so the type says what
        the code needs rather than what the caller happens to guarantee.
        """
        if name is None:
            raise CustomerNotRegisteredError
        return await self._customer_service.get_or_create(phone_key, name)

    async def authenticate(self, token: str | None) -> CustomerProfileDTO:
        """Return whose session this token is, refusing anything that is not a live one."""
        if not token:
            raise CustomerUnauthorizedError

        now = datetime.now(UTC)
        found = await CustomerSessionRepository.get_active_with_customer(
            self._session, self._digest(token), now=now
        )
        if found is None:
            raise CustomerUnauthorizedError

        row, customer = found
        await self._renew_if_stale(row, now=now)
        return _profile(customer)

    async def _renew_if_stale(self, row: CustomerSession, *, now: datetime) -> None:
        """Push the deadline forward, but only once the stored one has fallen a day behind.

        Thirty days from the last visit, written down at most once a day. Renewing on every
        request would express the same rule with an ``UPDATE`` per request — which is what made
        us reject sliding expiry in the first place.
        """
        fresh_deadline = now + timedelta(days=self._config.ttl_days)
        if row.expires_at > fresh_deadline - timedelta(hours=self._config.renew_after_hours):
            return
        await CustomerSessionRepository.renew(self._session, row, expires_at=fresh_deadline)

    async def close(self, token: str) -> None:
        """Sign out the device holding this token.

        Committed here for the same reason as `open`: «вы вышли» is answered before the
        request's own commit, and a signing-out that did not happen is one the passenger has
        no way of learning about — they close the tab believing the device is no longer in.
        """
        await CustomerSessionRepository.delete_by_token_hash(self._session, self._digest(token))
        await commit_now(self._session)

    async def close_all(self, customer_id: UUID) -> None:
        """Sign out every device of one passenger, including the one asking."""
        await CustomerSessionRepository.delete_for_customer(self._session, customer_id)
        await commit_now(self._session)
