"""Uploaded-media limits and delivery configuration."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BYTES_IN_MEGABYTE = 1024 * 1024
_TEN_MEGABYTES = 10 * BYTES_IN_MEGABYTE
_ONE_YEAR_SECONDS = 31_536_000


class MediaConfig(BaseSettings):
    """How large an upload may be and how long browsers may cache one."""

    model_config = SettingsConfigDict(
        env_prefix="MEDIA_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    max_upload_bytes: int = Field(
        default=_TEN_MEGABYTES,
        ge=1024,
        description="Largest accepted upload; a rejected file is never written to storage",
    )
    cache_max_age_seconds: int = Field(
        default=_ONE_YEAR_SECONDS,
        ge=0,
        description="Cache lifetime sent with a stored object; safe because object ids never change content",
    )
