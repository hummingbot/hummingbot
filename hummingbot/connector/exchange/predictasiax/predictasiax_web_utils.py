import gzip
import json
from typing import Any, Callable, Dict, List, Optional

import hummingbot.connector.exchange.predictasiax.predictasiax_constants as CONSTANTS
from hummingbot.connector.time_synchronizer import TimeSynchronizer
from hummingbot.core.api_throttler.async_throttler import AsyncThrottler
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTMethod
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


def public_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return CONSTANTS.REST_URL + path_url


def private_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return CONSTANTS.REST_URL + path_url


def market_data_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return CONSTANTS.MARKET_DATA_URL + path_url


def wss_url(domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    return CONSTANTS.WSS_URL


def response_data(response: Any) -> Any:
    """Most responses are wrapped as {"data": ..., "meta": {...}}; return the payload."""
    if isinstance(response, dict) and "data" in response:
        return response["data"]
    return response


def decode_ws_frame(data: Any) -> List[Dict[str, Any]]:
    """
    WebSocket frames are JSON text, or gzip-compressed JSON in binary frames. A frame holds one
    message or a list of messages. Returns the messages that are JSON objects.
    """
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(gzip.decompress(bytes(data)))
        except Exception:
            return []
    elif isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return []
    items = data if isinstance(data, list) else [data]
    return [item for item in items if isinstance(item, dict)]


def build_api_factory(
    throttler: Optional[AsyncThrottler] = None,
    time_synchronizer: Optional[TimeSynchronizer] = None,
    time_provider: Optional[Callable] = None,
    auth: Optional[AuthBase] = None,
) -> WebAssistantsFactory:
    throttler = throttler or create_throttler()
    return WebAssistantsFactory(throttler=throttler, auth=auth)


def create_throttler() -> AsyncThrottler:
    return AsyncThrottler(CONSTANTS.RATE_LIMITS)


async def get_current_server_time(
    throttler: Optional[AsyncThrottler] = None,
    domain: str = CONSTANTS.DEFAULT_DOMAIN,
) -> float:
    throttler = throttler or create_throttler()
    api_factory = build_api_factory(throttler=throttler)
    rest_assistant = await api_factory.get_rest_assistant()
    response: Dict[str, Any] = await rest_assistant.execute_request(
        url=public_rest_url(path_url=CONSTANTS.HEALTH_PATH_URL, domain=domain),
        method=RESTMethod.GET,
        throttler_limit_id=CONSTANTS.HEALTH_PATH_URL,
    )
    return float(response["meta"]["ts_ms"])
