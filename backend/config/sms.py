"""Configuration for the SMS provider behind the verification-code transport.

The names here are deliberately provider-neutral — `SMS_API_KEY`, `SMS_SENDER` and the rest —
while the defaults point at MTS Exolve, which is who is behind it today. Swapping provider
means rewriting `infrastructure.sms.provider` and pointing `SMS_BASE_URL` somewhere else,
without a renamed key in anybody's `.env`.

Neutral names buy stability for the common case, not for every case: the fields still have to
mean something, and what a gateway needs differs. Moving here from SMS Aero already cost two
of them — an account email that Exolve has no use for, and a text signature it replaces with
a rented number.
"""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SmsProviderConfig(BaseSettings):
    """Credentials and delivery options for the provider's HTTP gateway.

    Built only when `API_SMS_MODE` picks this transport, unlike every other config in
    `backend.config`: an install on the console transport has no credentials to give, and
    demanding them from it would make the development mode impossible to start.
    """

    model_config = SettingsConfigDict(
        env_prefix="SMS_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    api_key: SecretStr = Field(description="Application API key, sent as a bearer token")
    sender: str = Field(
        description="The rented number messages go out from, digits only — this is the sender"
    )
    base_url: str = Field(default="https://api.exolve.ru/", description="Gateway base URL")
    timeout_seconds: float = Field(
        default=15.0, gt=0, description="How long one send may take before it counts as failed"
    )
    echo_code: bool = Field(
        default=False,
        description="Keep the code visible in the log and the response while a real send is being checked",
    )
