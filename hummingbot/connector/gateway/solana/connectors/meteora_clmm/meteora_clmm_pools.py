"""Meteora DLMM pools and positions as Gateway's CLMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.adapter import Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.meteora_clmm import meteora_clmm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity, raw_units
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.NAME
PROGRAM = adapter.PROGRAM
#: Meteora's fee numerators are over 1e9; in percent, over 1e7.
_PER_1E9 = Decimal(10_000_000)


async def _pool(rpc: Rpc, address: str) -> tuple[dict, accounts.Account, int, int]:
    """A DLMM pool's fields, its account and its mints' decimals."""
    account = await pool_base.owned(rpc, address, PROGRAM, "Meteora DLMM pool")
    info = native.meteora_dlmm_pool(address, account.owner, account.data)
    mints = await accounts.mints(rpc, [info["token_x_mint"], info["token_y_mint"]])
    return info, account, mints[info["token_x_mint"]].decimals, mints[info["token_y_mint"]].decimals


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``ClmmPoolInfo``. The fee is the base fee plus the variable
    fee off the pool's volatility accumulator, brought to now."""
    info, account, dx, dy = await _pool(rpc, address)
    base, quote = await pool_base.held(rpc, {info["reserve_x"]: dx, info["reserve_y"]: dy})
    _, _, fee = native.meteora_dlmm_fee_rate(address, account.owner, account.data, adapter._now())
    return {
        "address": address,
        "baseTokenAddress": info["token_x_mint"],
        "quoteTokenAddress": info["token_y_mint"],
        "price": float(adapter.bin_price(info["active_id"], info["bin_step"], dx, dy)),
        "binStep": info["bin_step"],
        "activeBinId": info["active_id"],
        "baseTokenAmount": base,
        "quoteTokenAmount": quote,
        "feePct": float(fee / _PER_1E9),
    }


async def position_info(rpc: Rpc, position_address: str) -> dict[str, Any]:
    """One position, by its account's address."""
    await pool_base.position_exists(rpc, position_address, position_address, PROGRAM)
    return await adapter.position(rpc, position_address)


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    return await adapter.positions(rpc, wallet)


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    """What a Spot deposit over the range takes: the side given and what its
    range needs of the other. ``transactionCount`` is how many transactions
    fund it."""
    address = intent.poolAddress
    if intent.lowerPrice is None or intent.upperPrice is None:
        raise pool_base.PoolError("a DLMM deposit names lowerPrice and upperPrice")
    base_amount, quote_amount = intent.baseTokenAmount, intent.quoteTokenAmount
    info, _, dx, dy = await _pool(ctx.rpc, address)
    active, step = info["active_id"], info["bin_step"]
    # Refused as the build refuses it.
    adapter.check_sides(
        adapter.bin_price(active, step, dx, dy), intent.lowerPrice, intent.upperPrice, base_amount, quote_amount
    )
    low = adapter.bin_id_from_price(intent.lowerPrice, dx, dy, step, True)
    high = adapter.bin_id_from_price(intent.upperPrice, dx, dy, step, False)
    adapter.check_width(low, high, step)
    arrays = native.meteora_dlmm_bin_arrays(address, active, active)
    _, found = await accounts.read(ctx.rpc, list(arrays))
    read = [(k, a.owner, a.data) for k, a in found.items() if a is not None]
    ((_, active_x, active_y),) = native.meteora_dlmm_bins(address, read, active, active)

    def fill(amount: Decimal, y: bool) -> int:
        """What the range needs of the other side for ``amount`` of this one."""
        raw_in = raw_units(amount, dx if y else dy, "baseTokenAmount" if y else "quoteTokenAmount")
        return adapter.autofill_spot(active, step, raw_in, active_x, active_y, low, high, y)

    if base_amount is not None and quote_amount is not None:
        needed = fill(base_amount, True)
        base_limited = needed <= raw_units(quote_amount, dy, "quoteTokenAmount")
    else:
        base_limited = base_amount is not None
    if base_limited:
        raw_x, raw_y = raw_units(base_amount, dx, "baseTokenAmount"), fill(base_amount, True)
    else:
        raw_x, raw_y = fill(quote_amount, False), raw_units(quote_amount, dy, "quoteTokenAmount")
    slip = Decimal(1) + intent.slippagePct / 100
    base, quote = pool_base.units(raw_x, dx), pool_base.units(raw_y, dy)
    return {
        "poolAddress": address,
        "baseLimited": base_limited,
        "baseTokenAmount": base,
        "quoteTokenAmount": quote,
        "baseTokenAmountMax": float(Decimal(str(base)) * slip),
        "quoteTokenAmountMax": float(Decimal(str(quote)) * slip),
        "transactionCount": adapter.transactions_for(low, high),
    }
