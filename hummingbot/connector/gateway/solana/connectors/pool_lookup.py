"""The pool a trading pair trades in on one connector, found on GeckoTerminal
and checked on chain.

GeckoTerminal's pool search (``GET /search/pools``) answers the pools that
hold both mints, each with the value it holds. That answer only proposes
candidates: a pool is taken when the chain says the connector's program owns it
and it trades exactly the two mints, the one holding the most value when
several do. Nothing GeckoTerminal says about a pool is used beyond its address
and that ranking.
"""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from typing import Any, Awaitable, Callable

import aiohttp

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.connectors.pool_base import PoolError
from hummingbot.connector.gateway.solana.rpc import Rpc

API = "https://api.geckoterminal.com/api/v2"
NETWORK = "solana"
TIMEOUT_S = 10.0
#: GeckoTerminal's public API allows few calls a minute and, while it
#: throttles a caller, refuses a call (HTTP 429) or leaves it unanswered: both
#: are asked again after each of these waits, in seconds.
RETRY_WAITS_S = (5.0, 15.0)
#: How long a pair's search answer is kept: each connector asks for the same one.
SEARCH_TTL_S = 60.0
#: How many pages of results (20 pools each) are looked through.
SEARCH_PAGES = 3

_searched: dict[tuple[str, int], tuple[Any, float]] = {}


class PoolLookupUnavailable(PoolError):
    """GeckoTerminal did not answer the search: asking again later can succeed."""


async def _search(query: str, page: int) -> Any:
    kept = _searched.get((query, page))
    if kept is None or kept[1] <= time.monotonic():
        kept = _searched[(query, page)] = (await _ask(query, page), time.monotonic() + SEARCH_TTL_S)
    return kept[0]


async def _ask(query: str, page: int) -> Any:
    refused = ""
    for wait in (*RETRY_WAITS_S, None):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as session:
                async with session.get(
                    f"{API}/search/pools",
                    params={"query": query, "network": NETWORK, "page": str(page)},
                    headers={"accept": "application/json"},
                ) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    if resp.status != 429:
                        raise PoolError(f"GeckoTerminal answered HTTP {resp.status} for the pool search")
                    refused = "refused the pool search for its rate limit (HTTP 429)"
        except TimeoutError:
            refused = f"did not answer the pool search within {TIMEOUT_S:g}s"
        except aiohttp.ClientError as e:
            raise PoolLookupUnavailable(f"GeckoTerminal could not be reached ({type(e).__name__})") from None
        if wait is not None:
            await asyncio.sleep(wait)
    raise PoolLookupUnavailable(f"GeckoTerminal {refused}, {len(RETRY_WAITS_S) + 1} times: ask again in a minute")


async def find(
    rpc: Rpc,
    base_mint: str,
    quote_mint: str,
    connector: str,
    program: str,
    pool_info: Callable[[Rpc, str], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """The pool of ``connector`` that trades ``base_mint`` against
    ``quote_mint``, as its ``pool_info`` reads it from the chain: of the pools
    GeckoTerminal lists for the pair that ``program`` owns, the one holding
    the most value on the first page of results that has any. Raises
    :class:`PoolError` when none of :data:`SEARCH_PAGES` pages has one."""
    for page in range(1, SEARCH_PAGES + 1):
        listed = (await _search(f"{base_mint} {quote_mint}", page))["data"]
        if not listed:
            break
        ranked = sorted(
            listed, key=lambda pool: Decimal(pool["attributes"].get("reserve_in_usd") or "0"), reverse=True
        )
        addresses = [pool["attributes"]["address"] for pool in ranked]
        _, found = await accounts.read(rpc, addresses)
        for address in addresses:
            account = found[address]
            if account is None or account.owner != program:
                continue
            info = await pool_info(rpc, address)
            if {info["baseTokenAddress"], info["quoteTokenAddress"]} == {base_mint, quote_mint}:
                return info
    raise PoolError(
        f"GeckoTerminal lists no {connector} pool that trades {base_mint} against {quote_mint}: "
        "name the pool's address"
    )
