"""How close to departure a seat may still be taken."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BookingConfig(BaseSettings):
    """Timings of a booking."""

    model_config = SettingsConfigDict(
        env_prefix="BOOKING_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    sales_cutoff_minutes: int = Field(
        default=0,
        ge=0,
        description="Stop accepting bookings this many minutes before boarding",
    )
