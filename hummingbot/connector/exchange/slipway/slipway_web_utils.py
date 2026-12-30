import time
from typing import Optional

from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS
from hummingbot.core.api_throttler.async_throttler import AsyncThrottler
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTRequest
from hummingbot.core.web_assistant.rest_pre_processors import RESTPreProcessorBase
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class SlipwayRESTPreProcessor(RESTPreProcessorBase):
    """Adds the access code (practice exchange only) to every request, public data included."""

    def __init__(self, access_code: str = ""):
        self._access_code = access_code or ""

    async def pre_process(self, request: RESTRequest) -> RESTRequest:
        headers = dict(request.headers or {})
        if self._access_code:
            headers["Authorization"] = "Bearer " + self._access_code
        headers.setdefault("Content-Type", "application/json")
        request.headers = headers
        return request


def base_url(domain: Optional[str] = None) -> str:
    """The connector's domain is the bot API base URL; anything else means mainnet."""
    if domain and domain.startswith("http"):
        return domain.rstrip("/")
    return CONSTANTS.REST_URL


def public_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return base_url(domain) + path_url


def private_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return base_url(domain) + path_url


def build_api_factory(throttler: Optional[AsyncThrottler] = None, access_code: str = "",
                      auth: Optional[AuthBase] = None) -> WebAssistantsFactory:
    return WebAssistantsFactory(
        throttler=throttler or create_throttler(),
        auth=auth,
        rest_pre_processors=[SlipwayRESTPreProcessor(access_code)],
    )


def create_throttler() -> AsyncThrottler:
    return AsyncThrottler(CONSTANTS.RATE_LIMITS)


async def get_current_server_time(throttler: Optional[AsyncThrottler] = None,
                                  domain: str = CONSTANTS.DEFAULT_DOMAIN) -> float:
    # Transactions carry an account sequence, not a timestamp, so local time is enough.
    return time.time() * 1e3
