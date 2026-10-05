"""API routing and runtime-mode configuration."""

from enum import StrEnum

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SmsMode(StrEnum):
    """Verification-code transport runtime mode.

    ``CONSOLE`` is still the default: it needs no account, no money and no moderation, so it
    is what a fresh checkout and the test suite run on. ``PROVIDER`` is the real transport and
    the one a deployment picks — which provider is behind it is a fact about
    `infrastructure.sms.provider`, deliberately not about this name, so that changing provider
    never changes what a deployment writes in its `.env`. ``DISABLED`` refuses to send at all
    — it is what an install with no credentials should choose, so that an unconfigured
    deployment fails loudly instead of quietly printing codes where they can be read.
    """

    CONSOLE = "console"
    PROVIDER = "provider"
    DISABLED = "disabled"


class ApiConfig(BaseSettings):
    """Settings for API paths and runtime modes."""

    model_config = SettingsConfigDict(
        env_prefix="API_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    path: str = Field(default="/api/v1", description="Base API path")
    dev_mode: bool = Field(default=False, description="Development mode (relaxed CORS)")
    sms_mode: SmsMode = Field(default=SmsMode.CONSOLE, description="Verification-code transport runtime mode")
