"""Orca Whirlpools and their positions as Gateway's CLMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.orca_clmm import orca_clmm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.NAME
PROGRAM = adapter.PROGRAM_ID
#: Orca's rates are in millionths; in percent, over 1e4.
_PER_MILLION = Decimal(10_000)


async def _fee_pct(rpc: Rpc, address: str) -> float:
    """The pool's static fee, plus on a pool with an adaptive fee the variable
    part its oracle gives at the chain's time now."""
    oracle = native.orca_oracle_address(address)
    (_, found), clock = await accounts.read(rpc, [address, oracle]), await accounts.clock(rpc)
    read = {k: None if (a := found[k]) is None else (a.owner, a.data) for k in (address, oracle)}
    needs, rate = native.orca_fee_rate(read, address, clock.unix_timestamp)
    if needs:
        raise pool_base.PoolError(f"Orca pool {address}'s fee needs {', '.join(needs)}")
    return float(rate[2] / _PER_MILLION)


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``ClmmPoolInfo``: the active tick is its ``activeBinId``."""
    await pool_base.owned(rpc, address, PROGRAM, "Orca whirlpool")
    read = await adapter.read_pool(rpc, address)
    info = adapter.pool_info(read, address)
    base, quote = await pool_base.held(
        rpc, {read["vault_a"]: read["decimals_a"], read["vault_b"]: read["decimals_b"]}
    )
    return {
        **info,
        "price": float(info["price"]),
        "baseTokenAmount": base,
        "quoteTokenAmount": quote,
        "feePct": await _fee_pct(rpc, address),
    }


async def position_info(rpc: Rpc, position_address: str) -> dict[str, Any]:
    """One position, by its NFT's mint."""
    await pool_base.position_exists(rpc, position_address, adapter.position_address(position_address), PROGRAM)
    return await adapter.position_info(rpc, position_address)


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    return await adapter.positions_owned(rpc, wallet)


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    """The build takes at most what it quoted: the slippage bounds the price,
    not the amounts."""
    d = (await REGISTRY.adapter(NAME).quote(intent, ctx)).details
    return pool_base.liquidity_quote(
        intent,
        (d["token_max_a"], d["token_max_b"], d["token_max_a"], d["token_max_b"]),
        (d["decimals_a"], d["decimals_b"]),
    )
