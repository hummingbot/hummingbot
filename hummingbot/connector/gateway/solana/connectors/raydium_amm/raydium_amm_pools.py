"""Raydium CPMM pools as Gateway's AMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from hummingbot.connector.gateway.solana.adapter import REGISTRY, Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.raydium_amm import raydium_amm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.RaydiumCpmm.name
PROGRAM = adapter.PROGRAM_ID
#: Raydium's rates are in millionths; in percent, over 1e4.
_PER_MILLION = Decimal(10_000)


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``AmmPoolInfo``. The fee is the config's trade fee, plus
    the creator's on a pool that charges one."""
    pool, _ = await adapter.read_pool(rpc, address)
    info = adapter.pool_info(pool)
    fee = pool.config["trade_fee_rate"] / _PER_MILLION
    if pool.state["enable_creator_fee"]:
        fee += pool.config["creator_fee_rate"] / _PER_MILLION
    return {
        **info,
        **{k: float(info[k]) for k in ("price", "baseTokenAmount", "quoteTokenAmount")},
        "feePct": float(fee),
    }


async def position_info(rpc: Rpc, pool_address: str, wallet: str) -> dict[str, Any]:
    """Gateway's AMM position-info: the wallet's LP tokens and what they withdraw now."""
    return await adapter.position_info(rpc, pool_address, wallet)


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    d = (await REGISTRY.adapter(NAME).quote(intent, ctx)).details
    pool, _ = await adapter.read_pool(ctx.rpc, intent.poolAddress)
    return pool_base.liquidity_quote(
        intent,
        (d["amount_0"], d["amount_1"], d["max_0"], d["max_1"]),
        (pool.state["mint_0_decimals"], pool.state["mint_1_decimals"]),
    )
