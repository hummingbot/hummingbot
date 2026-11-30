"""Meteora DAMM v2 pools and positions as Gateway's AMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana.adapter import REGISTRY, Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.meteora_amm import meteora_amm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.MeteoraDamm.name
PROGRAM = adapter.PROGRAM_ID
#: Meteora's fee numerators are over 1e9; in percent, over 1e7.
_PER_1E9 = Decimal(10_000_000)


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``AmmPoolInfo``. The fee is the base fee in force at the
    pool's clock plus the dynamic fee, capped as the program caps it."""
    await pool_base.owned(rpc, address, PROGRAM, "Meteora DAMM v2 pool")
    pool = await adapter.read_pool(rpc, address)
    _, _, total, _ = native.damm_fee_rate(pool.data, await adapter.current_point(rpc, pool))
    return {**await adapter.pool_view(rpc, address), "feePct": float(total / _PER_1E9)}


async def position_info(rpc: Rpc, pool_address: str, wallet: str) -> dict[str, Any]:
    """Gateway's AMM position-info. A DAMM v2 position is an account, and a
    wallet may hold several in one pool: ``positions`` names each, and the
    amounts are their sum. ``lpTokenAmount`` is the position's liquidity."""
    pool = await adapter.read_pool(rpc, pool_address)
    rows = []
    for position in await adapter.positions_of(rpc, wallet):
        if position.pool.address != pool_address:
            continue
        view, f = adapter.position_view(position), position.fields
        rows.append(
            {
                "positionAddress": position.address,
                "lpTokenAmount": float(
                    f["unlocked_liquidity"] + f["vested_liquidity"] + f["permanent_locked_liquidity"]
                ),
                "baseTokenAmount": view["baseTokenAmount"],
                "quoteTokenAmount": view["quoteTokenAmount"],
            }
        )
    return {
        "poolAddress": pool_address,
        "walletAddress": wallet,
        "baseTokenAddress": pool.mint_a.address,
        "quoteTokenAddress": pool.mint_b.address,
        "lpTokenAmount": sum(row["lpTokenAmount"] for row in rows),
        "baseTokenAmount": sum(row["baseTokenAmount"] for row in rows),
        "quoteTokenAmount": sum(row["quoteTokenAmount"] for row in rows),
        "price": float(pool.price()),
        "positions": rows,
    }


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    d = (await REGISTRY.adapter(NAME).quote(intent, ctx)).details
    pool = await adapter.read_pool(ctx.rpc, intent.poolAddress)
    return pool_base.liquidity_quote(
        intent,
        (d["amount_a"], d["amount_b"], d["max_a"], d["max_b"]),
        (pool.mint_a.decimals, pool.mint_b.decimals),
    )
