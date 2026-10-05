"""Dispatcher (admin) access configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DispatcherConfig(BaseSettings):
    """Shared-password access settings for the dispatcher admin API."""

    model_config = SettingsConfigDict(
        env_prefix="DISPATCHER_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    password: SecretStr = Field(
        default=SecretStr("change-me"),
        description="Shared access password required by /admin endpoints (override in .env)",
    )
