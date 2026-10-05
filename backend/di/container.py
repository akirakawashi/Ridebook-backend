"""Application DI container assembly."""

from dishka import AsyncContainer, make_async_container
from dishka.integrations.fastapi import FastapiProvider

from backend.application.di_providers import ApplicationDIProvider
from backend.config.api import ApiConfig
from backend.config.di_providers import ConfigDIProvider
from backend.infrastructure.database.di_providers import DatabaseDIProvider
from backend.infrastructure.redis.di_providers import RedisDIProvider
from backend.infrastructure.s3.di_providers import S3DIProvider
from backend.infrastructure.sms.di_providers import SmsDIProvider


def build_container(api_config: ApiConfig) -> AsyncContainer:
    """Build the root Dishka container from all module-level providers."""
    return make_async_container(
        ConfigDIProvider(api_config),
        DatabaseDIProvider(),
        RedisDIProvider(),
        S3DIProvider(),
        SmsDIProvider(),
        ApplicationDIProvider(),
        FastapiProvider(),
    )
