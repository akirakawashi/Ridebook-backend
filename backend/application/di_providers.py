"""Dishka providers for application use-case services."""

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit import AuditService
from backend.application.bookings import BookingService
from backend.application.content import ContentService
from backend.application.customers import CustomerService
from backend.application.dictionary import DictionaryService
from backend.application.drivers import DriverService
from backend.application.media import MediaService
from backend.application.routes import RouteService
from backend.application.sessions import CustomerSessionService
from backend.application.trips import TripService
from backend.application.vehicles import VehicleService
from backend.application.verification import VerificationService
from backend.application.verification.sms import SmsService
from backend.config.booking import BookingConfig
from backend.config.media import MediaConfig
from backend.config.session import SessionConfig
from backend.config.verification import VerificationConfig
from backend.infrastructure.redis.cache import VerificationCacheService
from backend.infrastructure.s3 import S3ObjectStorage


class ApplicationDIProvider(Provider):
    """Expose request-scoped application use-case services."""

    @provide(scope=Scope.REQUEST)
    def trip_service(self, session: AsyncSession, booking_config: BookingConfig) -> TripService:
        """Provide the trip use-case service."""
        return TripService(session, booking_config)

    @provide(scope=Scope.REQUEST)
    def customer_service(self, session: AsyncSession) -> CustomerService:
        """Provide the passenger-account service."""
        return CustomerService(session)

    @provide(scope=Scope.REQUEST)
    def audit_service(self, session: AsyncSession) -> AuditService:
        """Provide the audit-log read service."""
        return AuditService(session)

    @provide(scope=Scope.REQUEST)
    def content_service(self, session: AsyncSession) -> ContentService:
        """Provide the editable site-content service."""
        return ContentService(session)

    @provide(scope=Scope.REQUEST)
    def dictionary_service(self, session: AsyncSession) -> DictionaryService:
        """Provide the city and stop dictionary service."""
        return DictionaryService(session)

    @provide(scope=Scope.REQUEST)
    def media_service(
        self,
        session: AsyncSession,
        object_storage: S3ObjectStorage,
        media_config: MediaConfig,
    ) -> MediaService:
        """Provide the uploaded-media service."""
        return MediaService(session, object_storage, media_config)

    @provide(scope=Scope.REQUEST)
    def route_service(self, session: AsyncSession, trip_service: TripService) -> RouteService:
        """Provide the route-template service, which persists generated runs through trips."""
        return RouteService(session, trip_service)

    @provide(scope=Scope.REQUEST)
    def driver_service(self, session: AsyncSession) -> DriverService:
        """Provide the driver-registry service."""
        return DriverService(session)

    @provide(scope=Scope.REQUEST)
    def vehicle_service(self, session: AsyncSession) -> VehicleService:
        """Provide the vehicle-registry service."""
        return VehicleService(session)

    @provide(scope=Scope.REQUEST)
    def verification_service(
        self,
        verification_cache_service: VerificationCacheService,
        sms_service: SmsService,
        verification_config: VerificationConfig,
    ) -> VerificationService:
        """Provide the phone-verification use-case service."""
        return VerificationService(verification_cache_service, sms_service, verification_config)

    @provide(scope=Scope.REQUEST)
    def customer_session_service(
        self,
        session: AsyncSession,
        customer_service: CustomerService,
        verification_service: VerificationService,
        session_config: SessionConfig,
    ) -> CustomerSessionService:
        """Provide the passenger sign-in service."""
        return CustomerSessionService(session, customer_service, verification_service, session_config)

    @provide(scope=Scope.REQUEST)
    def booking_service(
        self,
        session: AsyncSession,
        customer_service: CustomerService,
        verification_service: VerificationService,
        booking_config: BookingConfig,
    ) -> BookingService:
        """Provide the booking use-case service."""
        return BookingService(session, customer_service, verification_service, booking_config)
