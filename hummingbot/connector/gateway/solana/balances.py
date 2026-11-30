"""What a wallet holds, read from the chain.

SOL (the wallet's own lamports) and every SPL Token and Token-2022 account it
owns, summed per mint, each in token units by its mint's own decimals (read
from the mint account, Token-2022 extensions and all). A token account at
zero is left out; SOL is always there. Wrapped SOL is its own row, keyed by
the native mint: it is SOL held in a token account, and spendable only as a
token.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Optional

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.accounts import SOL_DECIMALS, TOKEN_PROGRAMS
from hummingbot.connector.gateway.solana.rpc import Rpc

#: The row a wallet's own lamports are under.
SOL = "SOL"


def _units(raw: int, decimals: int) -> Decimal:
    return Decimal(raw) / (Decimal(10) ** decimals)


async def _token_accounts(
    rpc: Rpc, owner: str, program: str
) -> list[accounts.TokenAccount]:
    result = await rpc.call(
        "getTokenAccountsByOwner",
        [
            owner,
            {"programId": program},
            {"encoding": "base64", "commitment": "confirmed"},
        ],
    )
    found = []
    for row in result["value"]:
        token = accounts.token_account(accounts.parse(row["account"]))
        if token is None:
            raise accounts.AccountsError(
                f"{row['pubkey']} is owned by {program} but is not a token account"
            )
        found.append(token)
    return found


async def raw_balances(rpc: Rpc, owner: str) -> tuple[int, dict[str, int]]:
    """``(lamports, {mint: raw amount})``: ``owner``'s SOL and its token
    accounts summed per mint, zeros included."""
    lamports, *by_program = await asyncio.gather(
        rpc.call("getBalance", [owner, {"commitment": "confirmed"}]),
        *(_token_accounts(rpc, owner, program) for program in TOKEN_PROGRAMS),
    )
    held: dict[str, int] = {}
    for tokens in by_program:
        for token in tokens:
            held[token.mint] = held.get(token.mint, 0) + token.amount
    return int(lamports["value"]), held


async def balances(
    rpc: Rpc, address: str, tokens: Optional[list[str]] = None
) -> dict[str, dict[str, Decimal]]:
    """Gateway's ``BalanceResponse`` (``POST /chains/solana/balances``):
    ``{"balances": {"SOL": amount, <mint>: amount}}`` in token units,
    ``address``'s SOL and every token it holds more than zero of (only
    ``tokens``, mint addresses, when given). Gateway keys a token in its
    token list by its symbol; the module keys every token by its mint."""
    lamports, held = await raw_balances(rpc, address)
    wanted = {
        m: raw for m, raw in held.items() if raw > 0 and (tokens is None or m in tokens)
    }
    # The wallet's holdings read fresh; its mints' decimals are shared.
    decimals = await accounts.decimals_of(rpc, sorted(wanted))
    out: dict[str, Decimal] = {SOL: _units(lamports, SOL_DECIMALS)}
    for mint, raw in sorted(wanted.items()):
        out[mint] = _units(raw, decimals[mint])
    return {"balances": out}
