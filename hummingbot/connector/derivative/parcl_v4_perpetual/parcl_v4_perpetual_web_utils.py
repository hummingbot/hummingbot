from __future__ import annotations

from typing import Any, Dict, Optional

from hummingbot.connector.derivative.parcl_v4_perpetual import parcl_v4_perpetual_constants as CONSTANTS
from hummingbot.connector.time_synchronizer import TimeSynchronizer
from hummingbot.core.api_throttler.async_throttler import AsyncThrottler
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTMethod
from hummingbot.core.web_assistant.rest_assistant import RESTAssistant
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


def public_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    """Build a validator REST URL for public reads."""
    base_url = CONSTANTS.REST_URLS.get(domain, CONSTANTS.REST_URLS[CONSTANTS.DEFAULT_DOMAIN])
    return f"{base_url.rstrip('/')}/{path_url.lstrip('/')}"


def private_rest_url(path_url: str, domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    """Build a validator REST URL for direct Agent Key transactions and account reads."""
    return public_rest_url(path_url=path_url, domain=domain)


def wss_url(domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    """Return the validator WebSocket URL for the given domain."""
    return CONSTANTS.WSS_URLS.get(domain, CONSTANTS.WSS_URLS[CONSTANTS.DEFAULT_DOMAIN])


def chain_id_for_domain(domain: str = CONSTANTS.DEFAULT_DOMAIN) -> str:
    """Return the pinned Parcl V4 chain ID for the given domain."""
    if domain not in CONSTANTS.CHAIN_IDS:
        raise ValueError(f"Unsupported Parcl V4 domain: {domain!r}")
    return CONSTANTS.CHAIN_IDS[domain]


def create_throttler() -> AsyncThrottler:
    return AsyncThrottler(CONSTANTS.RATE_LIMITS)


def build_api_factory(
    throttler: Optional[AsyncThrottler] = None,
    time_synchronizer: Optional[TimeSynchronizer] = None,
    domain: str = CONSTANTS.DEFAULT_DOMAIN,
    auth: Optional[AuthBase] = None,
) -> WebAssistantsFactory:
    throttler = throttler or create_throttler()
    return WebAssistantsFactory(
        throttler=throttler,
        auth=auth,
    )


async def get_current_server_time(
    throttler: Optional[AsyncThrottler] = None,
    domain: str = CONSTANTS.DEFAULT_DOMAIN,
) -> float:
    """
    Fetch current chain timestamp (in milliseconds) from `GET /v1/node/info`
    for Hummingbot's `TimeSynchronizer`.
    """
    api_factory = build_api_factory(throttler=throttler, domain=domain)
    rest_assistant = await api_factory.get_rest_assistant()
    response = await rest_assistant.execute_request(
        url=public_rest_url(CONSTANTS.NODE_INFO_PATH_URL, domain=domain),
        method=RESTMethod.GET,
        throttler_limit_id=CONSTANTS.NODE_INFO_PATH_URL,
    )
    block_ts = response.get("block_timestamp", 0)
    # Normalize seconds vs milliseconds to milliseconds as expected by TimeSynchronizer
    ts_val = float(block_ts)
    if 0 < ts_val < 1e12:
        ts_val *= 1000.0
    return ts_val


async def verify_node_chain_id(
    rest_assistant: RESTAssistant,
    domain: str = CONSTANTS.DEFAULT_DOMAIN,
) -> Dict[str, Any]:
    """
    Query `GET /v1/node/info` and assert the validator's `chain_id` matches the
    pinned chain ID for `domain`. Raises `ValueError` on mismatch (fail-closed).
    """
    expected_chain_id = chain_id_for_domain(domain)
    node_info = await rest_assistant.execute_request(
        url=public_rest_url(CONSTANTS.NODE_INFO_PATH_URL, domain=domain),
        method=RESTMethod.GET,
        throttler_limit_id=CONSTANTS.NODE_INFO_PATH_URL,
    )
    actual_chain_id = node_info.get("chain_id")
    if actual_chain_id != expected_chain_id:
        raise ValueError(
            f"Parcl V4 validator chain_id mismatch for domain {domain!r}: "
            f"expected {expected_chain_id!r}, got {actual_chain_id!r}"
        )
    return node_info
