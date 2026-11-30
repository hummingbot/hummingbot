"""What the pool connectors share: the answers Gateway's pool routes give,
read from the chain.

Each pool connector's folder holds an adapter (``<name>_adapter``), which
quotes and builds, and its readers (``<name>_pools``), which answer:

- ``PROGRAM``: the program that owns its pools;
- ``pool_info(rpc, address)``: Gateway's pool-info;
- ``quote_liquidity(ctx, intent)``: Gateway's quote-liquidity for an open;
- a concentrated pool (``clmm``): ``position_info(rpc, position)`` and
  ``positions_owned(rpc, wallet)``;
- a full-range pool (``amm``): ``position_info(rpc, pool, wallet)``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.intents import Liquidity, raw_units
from hummingbot.connector.gateway.solana.rpc import Rpc


class PoolError(ValueError):
    """A pool or position that cannot be read as asked."""


class PositionNotFound(PoolError):
    """A position that is not on chain: never opened, or closed."""


async def position_exists(rpc: Rpc, position: str, account: str, program: str) -> None:
    """Refuse ``position`` unless its ``account`` is on chain and ``program``'s:
    a closed position's account is gone. Raises :class:`PositionNotFound`."""
    _, found = await accounts.read(rpc, [account])
    if found[account] is None or found[account].owner != program:
        raise PositionNotFound(f"Position not found: {position} is not an open position (closed, or never opened)")


def units(raw: int, decimals: int) -> float:
    return float(Decimal(raw).scaleb(-decimals))


async def owned(rpc: Rpc, address: str, program: str, what: str) -> accounts.Account:
    """The account at ``address``, refused unless ``program`` owns it."""
    _, found = await accounts.read(rpc, [address])
    account = found[address]
    if account is None:
        raise PoolError(f"{what} {address} does not exist")
    if account.owner != program:
        raise PoolError(f"{address} is not a {what}: it is owned by {account.owner}")
    return account


async def held(rpc: Rpc, vaults: dict[str, int]) -> list[float]:
    """Each vault token account's balance in token units of its decimals."""
    _, found = await accounts.read(rpc, list(vaults))
    out = []
    for vault, decimals in vaults.items():
        token = accounts.token_account(found[vault])
        if token is None:
            raise PoolError(f"vault {vault} is not a token account")
        out.append(units(token.amount, decimals))
    return out


def liquidity_quote(
    intent: Liquidity, amounts: tuple[int, int, int, int], decimals: tuple[int, int]
) -> dict[str, Any]:
    """Gateway's quote-liquidity answer: what the deposit takes of each side
    (``amounts``: base, quote, and the most of each its slippage allows, raw).
    With both sides offered, the base binds when the pool takes all of it."""
    a0, a1, m0, m1 = amounts
    d0, d1 = decimals
    base: Optional[Decimal] = intent.baseTokenAmount
    quote: Optional[Decimal] = intent.quoteTokenAmount
    base_limited = (
        base is not None
        if quote is None or base is None
        else a0 >= raw_units(base, d0, "baseTokenAmount")
    )
    return {
        "poolAddress": intent.poolAddress,
        "baseLimited": base_limited,
        "baseTokenAmount": units(a0, d0),
        "quoteTokenAmount": units(a1, d1),
        "baseTokenAmountMax": units(m0, d0),
        "quoteTokenAmountMax": units(m1, d1),
    }
