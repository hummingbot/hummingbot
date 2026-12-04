"""Meteora DLMM Pro pools as Gateway's CLMM routes answer them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.adapter import Context
from hummingbot.connector.gateway.solana.connectors import pool_base
from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import Liquidity
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = adapter.NAME
PROGRAM = adapter.PROGRAM
#: The program's fee numerators are over 1e9; in percent, over 1e7.
_PER_1E9 = Decimal(10_000_000)


async def pool_info(rpc: Rpc, address: str) -> dict[str, Any]:
    """Gateway's ``ClmmPoolInfo``. ``binStep`` is the pool's tick spacing (a
    tick is 0.01%) and ``activeBinId`` its current tick. The fee is the base
    fee plus the volatility surcharge, decayed to now."""
    snapshot = adapter.Snapshot()
    try:
        info = await adapter.read_pool(rpc, snapshot, address)
    except adapter.DlmmProError as e:
        raise pool_base.PoolError(str(e)) from None
    x, y = info["token_x_mint"], info["token_y_mint"]
    dx, dy = adapter.decimals(snapshot, x), adapter.decimals(snapshot, y)
    base, quote = await pool_base.held(rpc, {info["reserve_x"]: dx, info["reserve_y"]: dy})
    account = snapshot.need(address, "pool")
    fee = native.meteora_dlmm_pro_fee_rate(address, account.owner, account.data, snapshot.need(adapter.CLOCK, "Clock").data)
    return {
        "address": address,
        "baseTokenAddress": x,
        "quoteTokenAddress": y,
        "baseTokenDecimals": dx,
        "quoteTokenDecimals": dy,
        "price": float(adapter.price_of(int(info["sqrt_price"]), dx, dy)),
        "binStep": info["tick_spacing"],
        "activeBinId": info["tick_current_id"],
        "baseTokenAmount": base,
        "quoteTokenAmount": quote,
        "feePct": float(Decimal(fee) / _PER_1E9),
        # DLMM Pro's own: the variable fee's state. The surcharge grows with
        # the square of the volatility accumulator, which swaps that move the
        # price raise (up to its maximum) and quiet time decays.
        "volatilityAccumulator": info["volatility_accumulator"],
        "volatilityReference": info["volatility_reference"],
        "maxVolatilityAccumulator": info["max_volatility_accumulator"],
        "dynamicFee": info["dynamic_fee_initialized"],
    }


def _units(raw: int, places: int) -> float:
    return pool_base.units(raw, places)


async def _position_row(rpc: Rpc, mint: str) -> dict[str, Any]:
    snapshot = adapter.Snapshot()
    try:
        pool, view = await adapter.read_position(rpc, snapshot, mint)
    except adapter.DlmmProError as e:
        raise pool_base.PositionNotFound(f"Position not found: {e}") from None
    info = native.meteora_dlmm_pro_pool(pool, PROGRAM, snapshot.need(pool, "pool").data)
    x, y = info["token_x_mint"], info["token_y_mint"]
    dx, dy = adapter.decimals(snapshot, x), adapter.decimals(snapshot, y)
    slots = view["slots"]
    lower = min((s[1] for s in slots), default=0)
    upper = max((s[2] for s in slots), default=0)
    fee_x, fee_y = view["fees"] or (0, 0)
    return {
        "address": mint,
        "poolAddress": pool,
        "baseTokenAddress": x,
        "quoteTokenAddress": y,
        "lowerPrice": float(adapter.price_at_tick(lower, dx, dy)),
        "upperPrice": float(adapter.price_at_tick(upper, dx, dy)),
        "price": float(adapter.price_of(int(info["sqrt_price"]), dx, dy)),
        "baseTokenAmount": _units(sum(s[5] for s in slots), dx),
        "quoteTokenAmount": _units(sum(s[6] for s in slots), dy),
        "baseFeeAmount": _units(fee_x, dx),
        "quoteFeeAmount": _units(fee_y, dy),
        # Ticks: the outer bounds of the position's ranges.
        "lowerBinId": lower,
        "upperBinId": upper,
        # DLMM Pro's own: the slot count (a new range takes the next index) and
        # what a delegate may do (bits: 1 add, 2 remove, 4 claim fee, 8 claim
        # reward, 16 change ranges).
        "activeTick": info["tick_current_id"],
        "slotCount": view["slot_count"],
        "delegatePermission": view["delegate_permission"],
        # DLMM Pro's own: every range the position holds.
        "ranges": [
            {
                "index": index,
                "lowerTick": low,
                "upperTick": high,
                "lowerPrice": float(adapter.price_at_tick(low, dx, dy)),
                "upperPrice": float(adapter.price_at_tick(high, dx, dy)),
                "liquidity": liquidity,
                "baseTokenAmount": _units(ax, dx),
                "quoteTokenAmount": _units(ay, dy),
            }
            for index, low, high, liquidity, _unlocked, ax, ay in slots
        ],
    }


async def position_info(rpc: Rpc, position_address: str) -> dict[str, Any]:
    """One position, by its NFT's mint."""
    return await _position_row(rpc, position_address)


async def _held_nfts(rpc: Rpc, wallet: str) -> list[str]:
    """The Token-2022 mints ``wallet`` holds exactly one of, at zero decimals."""
    result = await rpc.call(
        "getTokenAccountsByOwner",
        [wallet, {"programId": adapter.TOKEN_2022}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
    )
    mints = []
    for row in result["value"]:
        info = row["account"]["data"]["parsed"]["info"]
        if info["tokenAmount"]["decimals"] == 0 and info["tokenAmount"]["amount"] == "1":
            mints.append(info["mint"])
    return mints


async def _held(rpc: Rpc, wallet: str, address_of) -> list[str]:
    """The NFT mints ``wallet`` holds whose ``address_of`` account the program owns."""
    mints = await _held_nfts(rpc, wallet)
    if not mints:
        return []
    addresses = {mint: address_of(mint) for mint in mints}
    _, found = await accounts.read(rpc, list(addresses.values()))
    return [m for m, a in addresses.items() if found[a] is not None and found[a].owner == PROGRAM]


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    """``wallet``'s positions, found from the position NFTs it holds."""
    return [await _position_row(rpc, m) for m in await _held(rpc, wallet, native.meteora_dlmm_pro_position_address)]


async def order_info(rpc: Rpc, order_address: str) -> dict[str, Any]:
    """One limit order, by its NFT's mint: each tick it rests on, with what
    was placed there. What has filled is paid, and known, only on cancel."""
    snapshot = adapter.Snapshot()
    try:
        pool, legs = await adapter.read_order(rpc, snapshot, order_address)
    except adapter.DlmmProError as e:
        raise pool_base.PoolError(str(e)) from None
    info = native.meteora_dlmm_pro_pool(pool, PROGRAM, snapshot.need(pool, "pool").data)
    x, y = info["token_x_mint"], info["token_y_mint"]
    dx, dy = adapter.decimals(snapshot, x), adapter.decimals(snapshot, y)
    return {
        "address": order_address,
        "poolAddress": pool,
        "baseTokenAddress": x,
        "quoteTokenAddress": y,
        "price": float(adapter.price_of(int(info["sqrt_price"]), dx, dy)),
        "levels": [
            {
                "tick": tick,
                "side": "SELL" if is_ask else "BUY",
                "price": float(adapter.price_at_tick(tick, dx, dy)),
                "token": x if is_ask else y,
                "amount": _units(amount, dx if is_ask else dy),
            }
            for tick, is_ask, amount in legs
        ],
    }


async def orders_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    """``wallet``'s limit orders, found from the order NFTs it holds."""
    return [await order_info(rpc, m) for m in await _held(rpc, wallet, native.meteora_dlmm_pro_order_address)]


async def quote_liquidity(ctx: Context, intent: Liquidity) -> dict[str, Any]:
    """What a deposit over the range takes of each side at the pool's price."""
    try:
        quote = await adapter.ADAPTER.quote(intent, ctx)
    except adapter.DlmmProError as e:
        raise pool_base.PoolError(str(e)) from None
    d = quote.details
    info = native.meteora_dlmm_pro_pool(d["pool"], PROGRAM, next(data for k, _, data in d["accounts"] if k == d["pool"]))
    mints = await accounts.mints(ctx.rpc, [info["token_x_mint"], info["token_y_mint"]])
    dx, dy = mints[info["token_x_mint"]].decimals, mints[info["token_y_mint"]].decimals
    pad = 10_000 + d["slippage_bps"]
    amounts = (d["amount_x"], d["amount_y"], d["amount_x"] * pad // 10_000, d["amount_y"] * pad // 10_000)
    return pool_base.liquidity_quote(intent, amounts, (dx, dy))
