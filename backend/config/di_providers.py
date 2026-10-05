"""Dishka provider for application configuration objects."""

from dishka import Provider, Scope, provide

from backend.config.api import ApiConfig
from backend.config.booking import BookingConfig
from backend.config.database import DatabaseConfig
from backend.config.dispatcher import DispatcherConfig
from backend.config.media import MediaConfig
from backend.config.redis import RedisConfig
from backend.config.s3_storage import S3StorageConfig
from backend.config.session import SessionConfig
from backend.config.verification import VerificationConfig


class ConfigDIProvider(Provider):
    """Create config objects once and expose them as app-scoped dependencies."""

    def __init__(self, api_config: ApiConfig) -> None:
        """Accept the API config created in the FastAPI composition root."""
        super().__init__()
        self._api_config = api_config

    @provide(scope=Scope.APP)
    def api(self) -> ApiConfig:
        """Provide API settings."""
        return self._api_config

    @provide(scope=Scope.APP)
    def database(self) -> DatabaseConfig:
        """Provide database settings."""
        return DatabaseConfig()

    @provide(scope=Scope.APP)
    def dispatcher(self) -> DispatcherConfig:
        """Provide dispatcher access settings."""
        return DispatcherConfig()

    @provide(scope=Scope.APP)
    def s3_storage(self) -> S3StorageConfig:
        """Provide object-storage connection settings."""
        return S3StorageConfig()

    @provide(scope=Scope.APP)
    def media(self) -> MediaConfig:
        """Provide upload limits and cache settings."""
        return MediaConfig()

    @provide(scope=Scope.APP)
    def booking(self) -> BookingConfig:
        """Provide booking lifecycle settings."""
        return BookingConfig()

    @provide(scope=Scope.APP)
    def redis(self) -> RedisConfig:
        """Provide Redis connection settings."""
        return RedisConfig()

    @provide(scope=Scope.APP)
    def verification(self) -> VerificationConfig:
        """Provide phone-verification timings and limits."""
        return VerificationConfig()

    @provide(scope=Scope.APP)
    def session(self) -> SessionConfig:
        """Provide passenger session lifetime settings."""
        return SessionConfig()
