"""Dishka provider for the verification-code transport."""

from collections.abc import AsyncIterable

from dishka import Provider, Scope, provide

from backend.application.verification.sms import SmsService
from backend.config.api import ApiConfig, SmsMode
from backend.config.sms import SmsProviderConfig
from backend.infrastructure.sms.provider import SmsProviderService, sms_provider_lifecycle
from backend.infrastructure.sms.sms_service import ConsoleSmsService, DisabledSmsService


class SmsDIProvider(Provider):
    """Expose the SMS transport with application-scoped lifetime."""

    @provide(scope=Scope.APP)
    async def sms_service(self, api_config: ApiConfig) -> AsyncIterable[SmsService]:
        """Provide the transport the configured mode selects, and close it on shutdown.

        `SmsProviderConfig` is built inside the branch instead of being injected like every other
        config. Declaring it as a dependency would have Dishka build it whichever mode is
        selected, so a checkout running on the console transport would refuse to start for
        want of credentials it is never going to use.
        """
        if api_config.sms_mode is SmsMode.PROVIDER:
            settings = SmsProviderConfig()
            async with sms_provider_lifecycle(settings) as client:
                yield SmsProviderService(client, settings)
            return

        yield ConsoleSmsService() if api_config.sms_mode is SmsMode.CONSOLE else DisabledSmsService()
