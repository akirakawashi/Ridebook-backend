"""Passenger session lifetime settings."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SessionConfig(BaseSettings):
    """How long a passenger stays signed in, and how often that gets written down.

    The lifetime slides from the last visit rather than from the sign-in, so somebody who
    books every month is never asked for a code again. Recording that on every request would
    mean one ``UPDATE`` per request — the cost that makes sliding sessions expensive — so the
    deadline is only pushed once the stored one is a day behind.
    """

    model_config = SettingsConfigDict(
        env_prefix="SESSION_",
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    ttl_days: int = Field(default=30, ge=1, description="How long a session lives after its last use")
    renew_after_hours: int = Field(
        default=24,
        ge=1,
        description="How far the stored deadline must lag before a request pushes it forward",
    )
