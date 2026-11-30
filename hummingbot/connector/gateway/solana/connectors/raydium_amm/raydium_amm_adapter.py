"""Raydium CPMM (``raydium_cp_swap``): swaps in a named pool, deposits and
withdrawals of its LP token, the creator's fee claim, and new pools.

The pool's reserves, fees and Token-2022 transfer fees are applied as the
program applies them (Rust, ``condor_venue_raydium::cpmm``). A pool's
``base`` is its token 0 and ``quote`` its token 1, as Raydium names them.
A CPMM position is the owner's LP token, so an LP intent's ``position`` is
the pool's address.
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import condor_tx_py as native

from hummingbot.connector.gateway.solana.adapter import REGISTRY, Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.connectors.raydium_utils import (
    RAYDIUM_LOOKUP_TABLE,
    Snapshot,
    ata,
    declared,
    raw_amount,
    read_accounts,
    units,
)
from hummingbot.connector.gateway.solana.intents import Intent, IntentError, Liquidity, Swap, in_bps, slippage_bps_of
from hummingbot.connector.gateway.solana.ix import to_solders
from hummingbot.connector.gateway.solana.rpc import Rpc

PROGRAM_NAME = "Raydium CPMM"
_PROGRAM_IDS, _DISCRIMINATORS = declared(PROGRAM_NAME)
PROGRAM_ID = next(iter(_PROGRAM_IDS))
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


@dataclass(frozen=True)
class CpmmPool:
    """A CPMM pool read at one slot: its decoded state and config, and the
    accounts a quote takes."""

    address: str
    snapshot: Snapshot
    state: dict[str, Any]
    config: dict[str, Any]

    @property
    def pool_data(self) -> bytes:
        return self.snapshot.accounts[self.address][1]

    @property
    def quote_accounts(self) -> tuple:
        s, snap = self.state, self.snapshot
        return (
            self.address,
            snap.get(self.address, "CPMM pool"),
            snap.get(s["amm_config"], "CPMM config"),
            snap.get(s["token_0_vault"], "vault"),
            snap.get(s["token_1_vault"], "vault"),
            snap.get(s["token_0_mint"], "mint"),
            snap.get(s["token_1_mint"], "mint"),
        )

    def decimals(self, mint: str) -> int:
        if mint == self.state["token_0_mint"]:
            return self.state["mint_0_decimals"]
        if mint == self.state["token_1_mint"]:
            return self.state["mint_1_decimals"]
        raise IntentError(f"{mint} is not in CPMM pool {self.address}")

    def reserves(self) -> tuple[int, int]:
        """The vaults' balances less the fees they hold, as the program trades on."""
        return native.raydium_cpmm_reserves(self.quote_accounts, self.snapshot.epoch)


async def read_pool(
    rpc: Rpc, pool: str, extra: tuple[str, ...] = ()
) -> tuple[CpmmPool, Snapshot]:
    """``pool`` and everything a quote of it reads, at one slot; ``extra``
    accounts (the owner's LP account) are read in the same call."""
    first = await read_accounts(rpc, [pool])
    account = first.accounts.get(pool)
    if account is None:
        raise IntentError(f"CPMM pool {pool} does not exist")
    if account[0] != PROGRAM_ID:
        raise IntentError(f"{pool} is not a Raydium CPMM pool (owner {account[0]})")
    state = native.raydium_cpmm_pool(account[1])
    snapshot = await read_accounts(
        rpc,
        [
            pool,
            state["amm_config"],
            state["token_0_vault"],
            state["token_1_vault"],
            state["token_0_mint"],
            state["token_1_mint"],
            *extra,
        ],
    )
    state = native.raydium_cpmm_pool(snapshot.get(pool, "CPMM pool")[1])
    config = native.raydium_cpmm_config(
        snapshot.get(state["amm_config"], "CPMM config")[1]
    )
    return CpmmPool(pool, snapshot, state, config), snapshot


class RaydiumCpmm:
    name = "raydium_amm"
    program_ids = _PROGRAM_IDS
    discriminators = _DISCRIMINATORS
    #: A CPMM deposit is full range: an open is a deposit into the pool.
    takes_range = False

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, Liquidity):
            return await self._quote_lp(intent, ctx)
        raise IntentError(f"Raydium CPMM does not build a {type(intent).__name__}")

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        d = quote.details
        pool_data = base64.b64decode(d["pool_data"])
        if d["action"] == "swap":
            ixs = native.raydium_cpmm_build_swap(
                d["pool"],
                pool_data,
                intent.owner,
                d["input_mint"],
                d["base_input"],
                d["amount"],
                d["limit"],
            )
        elif d["action"] == "deposit":
            ixs = native.raydium_cpmm_build_deposit(
                d["pool"],
                pool_data,
                intent.owner,
                d["lp_amount"],
                d["max_0"],
                d["max_1"],
            )
        elif d["action"] == "withdraw":
            ixs = native.raydium_cpmm_build_withdraw(
                d["pool"],
                pool_data,
                intent.owner,
                d["lp_amount"],
                d["min_0"],
                d["min_1"],
            )
        else:
            raise IntentError(f"unknown CPMM quote action {d['action']!r}")
        step = Step(
            instructions=[to_solders(ix) for ix in ixs],
            lookup_tables=[RAYDIUM_LOOKUP_TABLE],
        )
        return Built(steps=[step])

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        pool_address = intent.poolAddress
        if pool_address is None:
            raise IntentError(
                "a Raydium CPMM swap names its poolAddress: the module does not look pools up"
            )
        pool, _ = await read_pool(ctx.rpc, pool_address)
        mints = {pool.state["token_0_mint"], pool.state["token_1_mint"]}
        if {intent.tokenIn, intent.tokenOut} != mints:
            raise IntentError(
                f"CPMM pool {pool_address} trades {sorted(mints)}, not {intent.tokenIn} for {intent.tokenOut}"
            )
        base_input = intent.exactIn
        fixed_mint = intent.tokenOut if not intent.exactIn else intent.tokenIn
        amount = raw_amount(intent.amount, pool.decimals(fixed_mint), "amount")
        gross = amount
        q = native.raydium_cpmm_quote_swap(
            pool.quote_accounts,
            pool.snapshot.epoch,
            int(time.time()),
            intent.tokenIn,
            base_input,
            amount,
            in_bps(intent.slippagePct),
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "swap",
                "pool": pool_address,
                "pool_data": base64.b64encode(pool.pool_data).decode(),
                "input_mint": intent.tokenIn,
                "output_mint": intent.tokenOut,
                "base_input": base_input,
                "amount": amount,
                "limit": q["limit"],
                # An exact-out swap's: the most its slippage lets it spend.
                **({} if base_input else {"max_in": q["limit"]}),
                "slot": pool.snapshot.slot,
                **{
                    k: q[k]
                    for k in (
                        "trade_fee",
                        "creator_fee",
                        "protocol_fee",
                        "fund_fee",
                        "input_transfer_fee",
                        "output_transfer_fee",
                    )
                },
            },
            in_amount=gross if base_input else q["amount_in"],
            out_amount=q["amount_out"],
            min_out=q["limit"] if base_input else q["amount_out"],
        )

    async def _quote_lp(self, intent: Liquidity, ctx: Context) -> Quote:
        if intent.action == "collect":
            raise IntentError(
                "a CPMM pool's fees stay in the pool: withdraw your share to take them"
            )
        # A CPMM position is the owner's LP token in the pool: every action
        # names the pool.
        pool_address = intent.poolAddress
        if slippage_bps_of(intent) is None:
            raise IntentError(
                f"an LP {intent.action} on Raydium CPMM names its slippagePct"
            )
        slippage = slippage_bps_of(intent)
        if intent.action in ("open", "add"):
            pool, _ = await read_pool(ctx.rpc, pool_address)
            s = pool.state
            amount_0 = (
                None
                if intent.baseTokenAmount is None
                else raw_amount(
                    intent.baseTokenAmount, s["mint_0_decimals"], "baseTokenAmount"
                )
            )
            amount_1 = (
                None
                if intent.quoteTokenAmount is None
                else raw_amount(
                    intent.quoteTokenAmount, s["mint_1_decimals"], "quoteTokenAmount"
                )
            )
            mint_0, mint_1 = s["token_0_mint"], s["token_1_mint"]
            named = {
                m: a
                for m, a in ((mint_0, amount_0), (mint_1, amount_1))
                if a is not None
            }
            most = named
            amount_0, amount_1 = most.get(mint_0), most.get(mint_1)
            q = native.raydium_cpmm_quote_deposit(
                pool.quote_accounts, pool.snapshot.epoch, amount_0, amount_1, slippage
            )
            return Quote(
                adapter=self.name,
                details={
                    "action": "deposit",
                    "pool": pool_address,
                    "pool_data": base64.b64encode(pool.pool_data).decode(),
                    "slot": pool.snapshot.slot,
                    **q,
                },
                deposits={
                    s["token_0_mint"]: q["amount_0"],
                    s["token_1_mint"]: q["amount_1"],
                },
            )
        # remove / close: a share of the owner's LP tokens.
        first, _ = await read_pool(ctx.rpc, pool_address)
        lp_account = ata(intent.owner, first.state["lp_mint"], TOKEN_PROGRAM)
        pool, snapshot = await read_pool(ctx.rpc, pool_address, (lp_account,))
        held = snapshot.accounts.get(lp_account)
        if held is None:
            raise IntentError(
                f"{intent.owner} holds no LP tokens of CPMM pool {pool_address}"
            )
        balance = int.from_bytes(held[1][64:72], "little")
        percentage = (
            Decimal(100) if intent.action == "close" else intent.percentageToRemove
        )
        lp_amount = int(Decimal(balance) * percentage / 100)
        if lp_amount <= 0:
            raise IntentError(
                f"{percentage}% of {intent.owner}'s {balance} LP tokens of {pool_address} is nothing"
            )
        q = native.raydium_cpmm_quote_withdraw(
            pool.quote_accounts, pool.snapshot.epoch, lp_amount, slippage
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "withdraw",
                "pool": pool_address,
                "pool_data": base64.b64encode(pool.pool_data).decode(),
                "lp_balance": balance,
                "slot": pool.snapshot.slot,
                **q,
            },
        )


def pool_info(pool: CpmmPool) -> dict[str, Any]:
    """The pool as Gateway's ``AmmPoolInfo`` names it, but its fee
    (``raydium_amm_pools.pool_info`` adds it): its mints, the reserves it trades
    on (the vaults less the fees they hold) in token units and the price of
    token 0 in token 1. An empty pool has no price: refused."""
    s = pool.state
    r0, r1 = pool.reserves()
    d0, d1 = s["mint_0_decimals"], s["mint_1_decimals"]
    if not r0:
        raise IntentError(f"CPMM pool {pool.address} holds none of its base: no price")
    return {
        "address": pool.address,
        "baseTokenAddress": s["token_0_mint"],
        "quoteTokenAddress": s["token_1_mint"],
        "baseTokenAmount": units(r0, d0),
        "quoteTokenAmount": units(r1, d1),
        "price": units(r1, d1) / units(r0, d0),
    }


REGISTRY.register(RaydiumCpmm())


async def position_info(rpc: Rpc, pool_address: str, wallet: str) -> dict[str, Any]:
    """``wallet``'s share of a CPMM pool, as an AMM ``position-info``:
    its LP tokens and what they withdraw now."""
    first, _ = await read_pool(rpc, pool_address)
    lp_account = ata(wallet, first.state["lp_mint"], TOKEN_PROGRAM)
    pool, snapshot = await read_pool(rpc, pool_address, (lp_account,))
    s = pool.state
    held = snapshot.accounts.get(lp_account)
    lp = 0 if held is None else int.from_bytes(held[1][64:72], "little")
    amount_0 = amount_1 = 0
    if lp:
        q = native.raydium_cpmm_quote_withdraw(
            pool.quote_accounts, pool.snapshot.epoch, lp, 0
        )
        amount_0, amount_1 = q["amount_0"], q["amount_1"]
    info = pool_info(pool)
    return {
        "poolAddress": pool_address,
        "walletAddress": wallet,
        "baseTokenAddress": s["token_0_mint"],
        "quoteTokenAddress": s["token_1_mint"],
        "lpTokenAmount": float(units(lp, s["lp_mint_decimals"])),
        "baseTokenAmount": float(units(amount_0, s["mint_0_decimals"])),
        "quoteTokenAmount": float(units(amount_1, s["mint_1_decimals"])),
        "price": float(info["price"]),
    }
