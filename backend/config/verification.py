"""Phone-verification timings, limits and the secret that peppers stored codes."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class VerificationConfig(BaseSettings):
    """How long a code lives, how often it may be asked for, and how many guesses it takes.

    The two send limits protect money rather than data: every message costs, and a phone
    number that receives five codes in an hour is not a passenger trying to board a bus.
    """

    model_config = SettingsConfigDict(
        env_prefix="VERIFICATION_",
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    code_ttl_seconds: int = Field(default=300, ge=30, description="How long a sent code stays valid")
    max_attempts: int = Field(default=5, ge=1, description="Guesses one code pays for before it is destroyed")
    resend_interval_seconds: int = Field(default=60, ge=1, description="Minimum pause between two codes")
    hourly_send_limit: int = Field(default=5, ge=1, description="Codes one number may receive per hour")
    confirmation_ttl_seconds: int = Field(
        default=900,
        ge=60,
        description="How long a confirmed phone can be spent on a booking or a sign-in",
    )
    secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Server-side pepper for the stored code digest. Empty is a development default: "
            "without it, reading the store is enough to read every code in flight."
        ),
    )
