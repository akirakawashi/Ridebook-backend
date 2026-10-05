"""Redis connection configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class RedisConfig(BaseSettings):
    """Where state with a deadline lives: today that is the phone-verification handshake.

    Nothing here is a cache in the "recompute it if it is gone" sense. A code that vanished
    cannot be recomputed — the passenger simply asks for a new one, which is why losing this
    store on a restart is an inconvenience rather than data loss. Anything that must survive
    one is a table instead: a passenger session is a row in `customer_session`, because
    signing everybody out on a deploy is not an inconvenience.
    """

    model_config = SettingsConfigDict(
        env_prefix="REDIS_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    host: str = Field(default="localhost", description="Redis host")
    port: int = Field(default=6379, description="Redis port")
    password: SecretStr = Field(
        default=SecretStr(""),
        description="Redis password; empty means the server asks for none",
    )
    db: int = Field(default=0, ge=0, description="Redis logical database index")
