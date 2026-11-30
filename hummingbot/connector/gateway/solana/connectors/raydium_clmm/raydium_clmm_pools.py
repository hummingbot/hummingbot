"""Raydium CLMM pools and positions as Gateway's CLMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana.adapter import REGISTRY, Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.raydium_clmm import raydium_clmm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.RaydiumClmm.name
PROGRAM = adapter.PROGRAM_ID
#: Raydium's rates are in millionths; in percent, over 1e4.
_PER_MILLION = Decimal(10_000)


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``ClmmPoolInfo``: the active tick is its ``activeBinId``,
    the fee its config's trade fee."""
    pool = await adapter.read_pool(rpc, address)
    s = pool.state
    config = native.raydium_clmm_config(pool.snapshot.get(s["amm_config"], "CLMM config")[1])
    info = adapter.pool_info(pool)
    base, quote = await pool_base.held(
        rpc, {s["token_vault_0"]: s["mint_decimals_0"], s["token_vault_1"]: s["mint_decimals_1"]}
    )
    return {
        **info,
        "price": float(info["price"]),
        "baseTokenAmount": base,
        "quoteTokenAmount": quote,
        "feePct": float(config["trade_fee_rate"] / _PER_MILLION),
    }


async def position_info(rpc: Rpc, position_address: str) -> dict[str, Any]:
    """One position, by its NFT's mint."""
    await pool_base.position_exists(
        rpc, position_address, native.raydium_clmm_address("position", position_address, 0), PROGRAM
    )
    return await adapter.position_info(rpc, position_address)


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    return await adapter.positions_owned(rpc, wallet)


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    d = (await REGISTRY.adapter(NAME).quote(intent, ctx)).details
    pool = await adapter.read_pool(ctx.rpc, intent.poolAddress)
    return pool_base.liquidity_quote(
        intent,
        (d["amount_0"], d["amount_1"], d["max_0"], d["max_1"]),
        (pool.state["mint_decimals_0"], pool.state["mint_decimals_1"]),
    )
