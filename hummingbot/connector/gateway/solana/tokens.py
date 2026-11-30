"""Tokens by symbol or mint address, from Jupiter's Tokens API.

A mint address is looked up as it is, verified or not. A symbol is not a
unique name on Solana: anyone can mint a token called SOL or USDC. So a symbol
names a token only when exactly one token Jupiter has verified carries it
(written as asked, else whatever its case); a symbol no verified token
carries, or one several do (WBTC, PEPE), is refused, and the mint address must
be named.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

from solders.pubkey import Pubkey

from hummingbot.connector.gateway.solana.connectors.jupiter import jupiter_tokens

#: A symbol missing from a verified list older than this is looked up in a fresh one.
VERIFIED_FRESH_S = 600.0


class TokenError(RuntimeError):
    """A symbol or mint address that names no one token."""


@dataclass(frozen=True)
class Token:
    address: str
    symbol: str
    name: str
    decimals: int

    def as_gateway(self) -> dict[str, Any]:
        """Gateway's token shape (``GET /tokens/{symbolOrAddress}``)."""
        return {
            "chainId": 101,
            "name": self.name,
            "symbol": self.symbol,
            "address": self.address,
            "decimals": self.decimals,
        }


def is_address(value: str) -> bool:
    try:
        Pubkey.from_string(value)
    except (ValueError, TypeError):
        return False
    return True


def _token(row: dict[str, Any]) -> Token:
    return Token(address=row["id"], symbol=row["symbol"], name=row["name"], decimals=int(row["decimals"]))


class Tokens:
    """Token lookups. A mint's symbol and decimals do not change, so a token
    is kept for the life of the process once looked up."""

    def __init__(self) -> None:
        self._by_address: dict[str, Token] = {}
        self._verified: dict[str, list[Token]] = {}
        self._verified_at: Optional[float] = None

    def known(self) -> list[Token]:
        """Every token looked up so far."""
        return list(self._by_address.values())

    async def get(self, symbol_or_address: str) -> Token:
        """The token ``symbol_or_address`` names. Raises :class:`TokenError`."""
        if is_address(symbol_or_address):
            return await self.by_address(symbol_or_address)
        return await self.by_symbol(symbol_or_address)

    async def by_address(self, address: str) -> Token:
        if address not in self._by_address:
            rows = await jupiter_tokens.by_mints([address])
            if not rows:
                raise TokenError(f"Jupiter knows no Solana token with the mint {address}")
            self._by_address[address] = _token(rows[0])
        return self._by_address[address]

    async def known_among(self, addresses: list[str]) -> dict[str, Token]:
        """The tokens of ``addresses`` that Jupiter knows, by address."""
        missing = [address for address in addresses if address not in self._by_address]
        for start in range(0, len(missing), jupiter_tokens.PER_SEARCH):
            for row in await jupiter_tokens.by_mints(missing[start:start + jupiter_tokens.PER_SEARCH]):
                self._by_address[row["id"]] = _token(row)
        return {address: self._by_address[address] for address in addresses if address in self._by_address}

    async def _load_verified(self) -> None:
        verified: dict[str, list[Token]] = {}
        for row in await jupiter_tokens.verified():
            verified.setdefault(row["symbol"].upper(), []).append(_token(row))
        self._verified = verified
        self._verified_at = time.monotonic()

    async def by_symbol(self, symbol: str) -> Token:
        """The one verified token with this symbol."""
        if self._verified_at is None or (
            symbol.upper() not in self._verified and time.monotonic() - self._verified_at > VERIFIED_FRESH_S
        ):
            await self._load_verified()
        any_case = self._verified.get(symbol.upper(), [])
        matches = [token for token in any_case if token.symbol == symbol] or any_case
        if not matches:
            raise TokenError(
                f"Jupiter has verified no Solana token with the symbol {symbol!r}: name its mint address"
            )
        if len(matches) > 1:
            raise TokenError(
                f"Jupiter has verified {len(matches)} Solana tokens with the symbol {symbol!r} "
                f"({', '.join(token.address for token in matches)}): name the mint address of the one meant"
            )
        self._by_address[matches[0].address] = matches[0]
        return matches[0]
