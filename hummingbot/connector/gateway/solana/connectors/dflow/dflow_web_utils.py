"""Calls to DFlow's Trading API: its endpoint, its key and its rate limit."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from hummingbot.connector.gateway.solana.connectors import router_base
from hummingbot.connector.gateway.solana.connectors.dflow import dflow_constants as CONSTANTS


def base_url() -> str:
    return CONSTANTS.PRODUCTION if router_base.api_key(CONSTANTS.NAME) else CONSTANTS.DEV


def tier() -> str:
    """Which endpoint the calls go to, for a log: whether the key is set, never the key."""
    if router_base.api_key(CONSTANTS.NAME):
        return f"{CONSTANTS.PRODUCTION}, production (API key set)"
    return f"{CONSTANTS.DEV}, keyless dev endpoint, rate limited (no API key set)"


async def request(
    method: str, path: str, *, params: Optional[Mapping[str, str]] = None, body: Optional[Any] = None
) -> Any:
    """The JSON DFlow answers for ``path``. A call refused for the rate limit
    (HTTP 429) is asked once more. Raises :class:`router_base.RouterError`."""
    key = router_base.api_key(CONSTANTS.NAME)
    return await router_base.request_json(
        CONSTANTS.NAME,
        method,
        f"{base_url()}{path}",
        params=params,
        body=body,
        headers={"x-api-key": key} if key else None,
        rate_limit_wait=CONSTANTS.RATE_LIMIT_WAIT_S,
    )
