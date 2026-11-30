"""Calls to Jupiter's API: its key, when one is set, and its rate limit."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from hummingbot.connector.gateway.solana.connectors import router_base
from hummingbot.connector.gateway.solana.connectors.jupiter import jupiter_constants as CONSTANTS


def tier() -> str:
    """Which tier the calls run on, for a log: whether the key is set, never the key."""
    if router_base.api_key(CONSTANTS.NAME):
        return "keyed tier (API key set)"
    return "keyless tier, rate limited (no API key set)"


async def request(
    method: str, url: str, *, params: Optional[Mapping[str, str]] = None, body: Optional[Any] = None
) -> Any:
    """The JSON Jupiter answers. A call refused for the rate limit (HTTP 429)
    is asked once more. Raises :class:`router_base.RouterError`."""
    key = router_base.api_key(CONSTANTS.NAME)
    return await router_base.request_json(
        CONSTANTS.NAME,
        method,
        url,
        params=params,
        body=body,
        headers={"x-api-key": key} if key else None,
        rate_limit_wait=CONSTANTS.RATE_LIMIT_WAIT_S,
    )
