"""Jupiter's Tokens API (https://developers.jup.ag/docs/tokens): token
metadata by mint, and the tokens Jupiter has verified.

Each row carries ``id`` (the mint), ``symbol``, ``name``, ``decimals`` and
``isVerified``. A symbol is not a unique name on Solana (anyone can mint a
token called SOL), so a symbol is only ever looked up among verified tokens.
"""

from __future__ import annotations

from typing import Any, Sequence

from hummingbot.connector.gateway.solana.connectors import router_base
from hummingbot.connector.gateway.solana.connectors.jupiter import jupiter_constants as CONSTANTS, jupiter_web_utils

#: How many mints one search takes.
PER_SEARCH = CONSTANTS.TOKENS_PER_SEARCH


def _rows(answer: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(answer, list):
        raise router_base.RouterError(CONSTANTS.NAME, f"answered {type(answer).__name__} for {what}, not a list")
    return answer


async def verified() -> list[dict[str, Any]]:
    """Every token Jupiter has verified."""
    answer = await jupiter_web_utils.request(
        "GET", CONSTANTS.TOKEN_TAG_URL, params={"query": CONSTANTS.VERIFIED_TAG}
    )
    return _rows(answer, "its verified tokens")


async def by_mints(mints: Sequence[str]) -> list[dict[str, Any]]:
    """The tokens of ``mints`` that Jupiter knows, verified or not."""
    if not 0 < len(mints) <= CONSTANTS.TOKENS_PER_SEARCH:
        raise ValueError(f"1 to {CONSTANTS.TOKENS_PER_SEARCH} mints are looked up at once, not {len(mints)}")
    answer = await jupiter_web_utils.request(
        "GET", CONSTANTS.TOKEN_SEARCH_URL, params={"query": ",".join(mints)}
    )
    return [row for row in _rows(answer, "a token search") if row.get("id") in mints]
