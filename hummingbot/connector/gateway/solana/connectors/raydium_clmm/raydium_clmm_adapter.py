"""Raydium CLMM (``raydium_clmm``): swaps in a named pool, and positions —
open (the position NFT under SPL Token with metadata, as Raydium's SDK opens them,
or under Token-2022), add, remove, collect and close.

The swap walks the pool's tick arrays as the program does (dynamic fees,
limit orders and Token-2022 transfer fees included; Rust,
``condor_venue_raydium::clmm``); the adapter reads the tick arrays the walk
needs, more when it runs past them. A position is named by its NFT's mint,
as Raydium names it. A pool's ``base`` is its token 0 and ``quote`` its
token 1.
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Any, Optional

import condor_tx_py as native
from condor_tx_py import NativeError
from solders.keypair import Keypair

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
from hummingbot.connector.gateway.solana.intents import (
    Intent,
    IntentError,
    Liquidity,
    Swap,
    check_on_grid,
    in_bps,
    share_of,
    slippage_bps_of,
)
from hummingbot.connector.gateway.solana.ix import to_solders
from hummingbot.connector.gateway.solana.rpc import Rpc

PROGRAM_NAME = "Raydium CLMM"
_PROGRAM_IDS, _DISCRIMINATORS = declared(PROGRAM_NAME)
PROGRAM_ID = next(iter(_PROGRAM_IDS))
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

#: Tick arrays read for a swap at first, and the most it may walk.
FIRST_TICK_ARRAYS = 6
MAX_TICK_ARRAYS = 24
#: The last tick each side of 0 (the program's ``tick_math::MAX_TICK``).
MAX_TICK = 443636
NEEDS_TICK_ARRAY = "needs tick array"


def _deposits(pool: "ClmmPool", details: dict) -> dict[str, int]:
    """What a deposit quote takes from the owner, per mint."""
    s = pool.state
    return {
        s["token_mint_0"]: details["amount_0"],
        s["token_mint_1"]: details["amount_1"],
    }


@dataclass(frozen=True)
class ClmmPool:
    """A CLMM pool read at one slot, with the tick arrays asked for."""

    address: str
    snapshot: Snapshot
    state: dict[str, Any]
    extension: Optional[tuple[str, bytes]]
    tick_arrays: list[int]

    @property
    def pool_data(self) -> bytes:
        return self.snapshot.accounts[self.address][1]

    @property
    def programs(self) -> tuple[str, str]:
        s, snap = self.state, self.snapshot
        return (
            snap.get(s["token_mint_0"], "mint")[0],
            snap.get(s["token_mint_1"], "mint")[0],
        )

    @property
    def quote_accounts(self) -> tuple:
        s, snap = self.state, self.snapshot
        arrays = []
        for start in self.tick_arrays:
            account = snap.accounts.get(tick_array_address(self.address, start))
            if account is not None:
                arrays.append(account)
        return (
            self.address,
            snap.get(self.address, "CLMM pool"),
            snap.get(s["amm_config"], "CLMM config"),
            snap.get(s["token_mint_0"], "mint"),
            snap.get(s["token_mint_1"], "mint"),
            self.extension,
            arrays,
        )

    def decimals(self, mint: str) -> int:
        if mint == self.state["token_mint_0"]:
            return self.state["mint_decimals_0"]
        if mint == self.state["token_mint_1"]:
            return self.state["mint_decimals_1"]
        raise IntentError(f"{mint} is not in CLMM pool {self.address}")


def tick_array_address(pool: str, start: int) -> str:
    return native.raydium_clmm_address("tick_array", pool, start)


async def read_pool(
    rpc: Rpc, pool: str, tick_arrays: tuple[int, ...] = (), extra: tuple[str, ...] = ()
) -> ClmmPool:
    """``pool``, its config, mints and bitmap extension, the tick arrays
    starting at ``tick_arrays`` and ``extra`` accounts, all at one slot."""
    first = await read_accounts(rpc, [pool])
    account = first.accounts.get(pool)
    if account is None:
        raise IntentError(f"CLMM pool {pool} does not exist")
    if account[0] != PROGRAM_ID:
        raise IntentError(f"{pool} is not a Raydium CLMM pool (owner {account[0]})")
    state = native.raydium_clmm_pool(account[1])
    extension_address = native.raydium_clmm_address("bitmap_extension", pool, 0)
    snapshot = await read_accounts(
        rpc,
        [
            pool,
            state["amm_config"],
            state["token_mint_0"],
            state["token_mint_1"],
            extension_address,
            *(tick_array_address(pool, start) for start in tick_arrays),
            *extra,
        ],
    )
    state = native.raydium_clmm_pool(snapshot.get(pool, "CLMM pool")[1])
    return ClmmPool(
        address=pool,
        snapshot=snapshot,
        state=state,
        extension=snapshot.accounts.get(extension_address),
        tick_arrays=list(tick_arrays),
    )


def sqrt_price_x64(price: Decimal, decimals_0: int, decimals_1: int) -> int:
    """A price of token 0 in token 1 (token units) as a Q64.64 sqrt price of
    raw units, rounded down."""
    with localcontext() as c:
        c.prec = 60
        scaled = price * Decimal(10) ** (decimals_1 - decimals_0)
        return int(
            (scaled.sqrt() * Decimal(2) ** 64).to_integral_value(rounding=ROUND_FLOOR)
        )


def price_at_tick(tick: int, decimals_0: int, decimals_1: int) -> Decimal:
    with localcontext() as c:
        c.prec = 60
        sqrt = Decimal(native.raydium_clmm_sqrt_price_at_tick(tick)) / Decimal(2) ** 64
        return sqrt * sqrt * Decimal(10) ** (decimals_0 - decimals_1)


def pool_price(state: dict[str, Any]) -> Decimal:
    """The pool's price now, token 0 in token 1, from its sqrt price."""
    with localcontext() as c:
        c.prec = 60
        sqrt = Decimal(state["sqrt_price_x64"]) / Decimal(2) ** 64
        return (
            sqrt
            * sqrt
            * Decimal(10) ** (state["mint_decimals_0"] - state["mint_decimals_1"])
        )


def tick_for_price(price: Decimal, state: dict[str, Any]) -> int:
    """The usable tick on the pool's spacing for ``price`` (token 0 in token
    1, token units), as an open's edge takes it."""
    return native.raydium_clmm_tick_for_sqrt_price(
        sqrt_price_x64(price, state["mint_decimals_0"], state["mint_decimals_1"]),
        state["tick_spacing"],
    )


def open_ticks(intent: Liquidity, state: dict[str, Any]) -> tuple[int, int]:
    """An open's lower and upper tick, on the pool's spacing. A one-sided
    range that left out its inner edge (:attr:`Liquidity.from_price`) starts at
    the price as the pool's state reads it: a quote-only range's upper tick
    is the last usable one at or below the current tick, a base-only range's
    lower tick the first above it (the program takes only token 1 when the
    current tick is at or past the upper, only token 0 when it is below the
    lower)."""
    spacing, current = state["tick_spacing"], state["tick_current"]
    at = current // spacing * spacing
    if intent.by_index:
        lower, upper = intent.lower_index, intent.upper_index
        assert lower is not None and upper is not None
        check_on_grid("lower_index", lower, spacing, MAX_TICK)
        check_on_grid("upper_index", upper, spacing, MAX_TICK)
        if lower >= upper:
            raise IntentError(
                f"lower_index ({lower}) must be below upper_index ({upper})"
            )
        return lower, upper

    def tick(price: Optional[Decimal]) -> int:
        assert price is not None
        return tick_for_price(price, state)

    if intent.from_price == "upperPrice":
        lower, upper = tick(intent.lowerPrice), at
        if lower >= upper:
            raise IntentError(
                f"lowerPrice {intent.lowerPrice} is not below the price "
                f"{pool_price(state):.6g} by a tick: a quote-only range runs from "
                "the price down to it"
            )
        return lower, upper
    if intent.from_price == "lowerPrice":
        lower, upper = at + spacing, tick(intent.upperPrice)
        if lower >= upper:
            raise IntentError(
                f"upperPrice {intent.upperPrice} is not above the price "
                f"{pool_price(state):.6g} by a tick: a base-only range runs from "
                "the price up to it"
            )
        return lower, upper
    lower, upper = tick(intent.lowerPrice), tick(intent.upperPrice)
    if lower >= upper:
        raise IntentError(
            f"{intent.lowerPrice}-{intent.upperPrice} rounds to one tick ({lower}) at spacing {spacing}: widen the range"
        )
    return lower, upper


async def _quote_swap_walk(
    rpc: Rpc,
    pool_address: str,
    input_mint: str,
    base_input: bool,
    amount: int,
    slippage: int,
) -> tuple[ClmmPool, dict]:
    """Read the pool with the tick arrays a swap walks and quote it, reading
    more tick arrays when the walk runs past them."""
    pool = await read_pool(rpc, pool_address)
    zero_for_one = input_mint == pool.state["token_mint_0"]
    count = FIRST_TICK_ARRAYS
    while True:
        starts = native.raydium_clmm_swap_tick_arrays(
            pool.quote_accounts, pool.snapshot.epoch, zero_for_one, count
        )
        pool = await read_pool(rpc, pool_address, tuple(starts))
        try:
            quote = native.raydium_clmm_quote_swap(
                pool.quote_accounts,
                pool.snapshot.epoch,
                int(time.time()),
                input_mint,
                base_input,
                amount,
                slippage,
            )
            return pool, quote
        except NativeError as e:
            if NEEDS_TICK_ARRAY not in str(e) or count >= MAX_TICK_ARRAYS:
                raise IntentError(f"CLMM pool {pool_address}: {e}") from None
            count *= 2


class RaydiumClmm:
    name = "raydium_clmm"
    program_ids = _PROGRAM_IDS
    discriminators = _DISCRIMINATORS
    takes_range = True

    #: Open positions with a Token-2022 NFT. The SPL Token NFT it replaces
    #: comes with a Metaplex metadata account whose rent a close never returns.
    nft_2022 = True

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, Liquidity):
            if intent.action == "open":
                return await self._quote_open(intent, ctx)
            if intent.action == "add":
                return await self._quote_add(intent, ctx)
            return await self._quote_withdraw(intent, ctx)
        raise IntentError(f"Raydium CLMM does not build a {type(intent).__name__}")

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        d = quote.details
        pool_data = base64.b64decode(d["pool_data"])
        programs = tuple(d["programs"])
        signers: list[Keypair] = []
        created: dict[str, str] = {}
        if d["action"] == "swap":
            ixs = native.raydium_clmm_build_swap(
                d["pool"],
                pool_data,
                programs,
                intent.owner,
                d["input_mint"],
                d["base_input"],
                d["amount"],
                d["limit"],
                d["tick_arrays"],
                d["extension"],
            )
        elif d["action"] == "open":
            nft = Keypair()
            signers.append(nft)
            ixs = native.raydium_clmm_build_open(
                d["pool"],
                pool_data,
                programs,
                intent.owner,
                str(nft.pubkey()),
                d["nft_2022"],
                d["tick_lower"],
                d["tick_upper"],
                _deposit(d),
                d["needs_extension"],
            )
            # A Raydium CLMM position goes by its NFT's mint.
            created["position"] = str(nft.pubkey())
        elif d["action"] == "add":
            ixs = native.raydium_clmm_build_increase(
                d["pool"],
                pool_data,
                programs,
                intent.owner,
                _position(d),
                _deposit(d),
                d["needs_extension"],
            )
        elif d["action"] == "withdraw":
            ixs = native.raydium_clmm_build_decrease(
                d["pool"],
                pool_data,
                programs,
                intent.owner,
                _position(d),
                d["liquidity"],
                d["min_0"],
                d["min_1"],
                d["reward_programs"],
                d["needs_extension"],
                d["close"],
            )
        else:
            raise IntentError(f"unknown CLMM quote action {d['action']!r}")
        step = Step(
            instructions=[to_solders(ix) for ix in ixs],
            lookup_tables=[RAYDIUM_LOOKUP_TABLE],
            signers=signers,
        )
        return Built(steps=[step], created=created)

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise IntentError(
                "a Raydium CLMM swap names its poolAddress: the module does not look pools up"
            )
        first = await read_pool(ctx.rpc, intent.poolAddress)
        mints = {first.state["token_mint_0"], first.state["token_mint_1"]}
        if {intent.tokenIn, intent.tokenOut} != mints:
            raise IntentError(
                f"CLMM pool {intent.poolAddress} trades {sorted(mints)}, not {intent.tokenIn} for {intent.tokenOut}"
            )
        base_input = intent.exactIn
        fixed_mint = intent.tokenOut if not intent.exactIn else intent.tokenIn
        amount = raw_amount(intent.amount, first.decimals(fixed_mint), "amount")
        gross = amount
        pool, q = await _quote_swap_walk(
            ctx.rpc,
            intent.poolAddress,
            intent.tokenIn,
            base_input,
            amount,
            in_bps(intent.slippagePct),
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "swap",
                "pool": intent.poolAddress,
                "pool_data": base64.b64encode(pool.pool_data).decode(),
                "programs": list(pool.programs),
                "input_mint": intent.tokenIn,
                "output_mint": intent.tokenOut,
                "base_input": base_input,
                "amount": amount,
                "limit": q["limit"],
                # An exact-out swap's: the most its slippage lets it spend.
                **({} if base_input else {"max_in": q["limit"]}),
                "tick_arrays": q["tick_arrays"],
                "extension": pool.extension is not None,
                "slot": pool.snapshot.slot,
                **{
                    k: q[k]
                    for k in (
                        "trade_fee",
                        "input_transfer_fee",
                        "output_transfer_fee",
                        "tick_after",
                    )
                },
            },
            in_amount=gross if base_input else q["amount_in"],
            out_amount=q["amount_out"],
            min_out=q["limit"] if base_input else q["amount_out"],
        )

    async def _deposit_details(
        self, ctx: Context, pool: ClmmPool, intent: Liquidity, lower: int, upper: int
    ) -> dict:
        s = pool.state
        amount_0 = (
            None
            if intent.baseTokenAmount is None
            else raw_amount(
                intent.baseTokenAmount, s["mint_decimals_0"], "baseTokenAmount"
            )
        )
        amount_1 = (
            None
            if intent.quoteTokenAmount is None
            else raw_amount(
                intent.quoteTokenAmount, s["mint_decimals_1"], "quoteTokenAmount"
            )
        )
        mint_0, mint_1 = s["token_mint_0"], s["token_mint_1"]
        named = {
            m: a for m, a in ((mint_0, amount_0), (mint_1, amount_1)) if a is not None
        }
        most = named
        amount_0 = most.get(mint_0)
        amount_1 = most.get(mint_1)
        try:
            q = native.raydium_clmm_quote_deposit(
                pool.quote_accounts,
                pool.snapshot.epoch,
                lower,
                upper,
                amount_0,
                amount_1,
                slippage_bps_of(intent),
            )
        except NativeError as e:
            # The deposit cannot be made as asked (a one-sided amount on the
            # side the range does not take, say): the caller's to change.
            raise IntentError(f"CLMM pool {pool.address}: {e}") from None
        if q["needs_extension"] and pool.extension is None:
            raise IntentError(
                f"CLMM pool {pool.address} has no tick-array bitmap extension for that range"
            )
        return {
            "pool": pool.address,
            "pool_data": base64.b64encode(pool.pool_data).decode(),
            "programs": list(pool.programs),
            "tick_lower": lower,
            "tick_upper": upper,
            "slot": pool.snapshot.slot,
            **q,
        }

    async def _quote_open(self, intent: Liquidity, ctx: Context) -> Quote:
        pool = await read_pool(ctx.rpc, intent.poolAddress)
        s = pool.state
        d0, d1 = s["mint_decimals_0"], s["mint_decimals_1"]
        lower, upper = open_ticks(intent, s)
        details = await self._deposit_details(ctx, pool, intent, lower, upper)
        return Quote(
            adapter=self.name,
            details={
                "action": "open",
                "nft_2022": self.nft_2022,
                #: The price the range was read against.
                "price": str(pool_price(s)),
                "lower_price": str(price_at_tick(lower, d0, d1)),
                "upper_price": str(price_at_tick(upper, d0, d1)),
                **details,
            },
            deposits=_deposits(pool, details),
        )

    async def _position(
        self, ctx: Context, owner: str, nft_mint: str
    ) -> tuple[dict, bytes, str]:
        """``(position, its data, the NFT's token program)``, refused unless
        ``owner`` holds the NFT."""
        address = native.raydium_clmm_address("position", nft_mint, 0)
        snap = await read_accounts(ctx.rpc, [address, nft_mint])
        account = snap.accounts.get(address)
        if account is None or account[0] != PROGRAM_ID:
            raise IntentError(f"{nft_mint} is not a Raydium CLMM position NFT")
        nft_program = snap.get(nft_mint, "position NFT mint")[0]
        held = (
            await read_accounts(ctx.rpc, [ata(owner, nft_mint, nft_program)])
        ).accounts
        account_data = next(iter(held.values()))
        if (
            account_data is None
            or int.from_bytes(account_data[1][64:72], "little") != 1
        ):
            raise IntentError(f"{owner} does not hold CLMM position {nft_mint}")
        return native.raydium_clmm_position(account[1]), account[1], nft_program

    async def _quote_add(self, intent: Liquidity, ctx: Context) -> Quote:
        position, data, nft_program = await self._position(
            ctx, intent.owner, intent.positionAddress
        )
        pool = await read_pool(ctx.rpc, position["pool_id"])
        details = await self._deposit_details(
            ctx,
            pool,
            intent,
            position["tick_lower_index"],
            position["tick_upper_index"],
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "add",
                "nft_mint": intent.positionAddress,
                "nft_program": nft_program,
                "position_data": base64.b64encode(data).decode(),
                **details,
            },
            deposits=_deposits(pool, details),
        )

    async def _quote_withdraw(self, intent: Liquidity, ctx: Context) -> Quote:
        position, data, nft_program = await self._position(
            ctx, intent.owner, intent.positionAddress
        )
        first = await read_pool(ctx.rpc, position["pool_id"])
        spacing = first.state["tick_spacing"]
        starts = tuple(
            dict.fromkeys(
                native.raydium_clmm_tick_array_start(t, spacing)
                for t in (position["tick_lower_index"], position["tick_upper_index"])
            )
        )
        reward_mints = tuple(mint for _, mint in first.state["rewards"])
        pool = await read_pool(ctx.rpc, position["pool_id"], starts, reward_mints)
        held = position["liquidity"]
        if intent.action == "remove":
            liquidity = share_of(held, intent.percentageToRemove)
            if liquidity <= 0:
                raise IntentError(
                    f"{intent.percentageToRemove}% of position {intent.positionAddress}'s liquidity ({held}) is nothing"
                )
        else:
            liquidity = held if intent.action == "close" else 0
        if liquidity and slippage_bps_of(intent) is None:
            raise IntentError(
                f"an LP {intent.action} on Raydium CLMM names its slippagePct"
            )
        q = native.raydium_clmm_quote_withdraw(
            pool.quote_accounts,
            pool.snapshot.epoch,
            data,
            liquidity,
            # A collect withdraws no liquidity: there is nothing to slip.
            slippage_bps_of(intent) if liquidity else 0,
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "withdraw",
                "close": intent.action == "close",
                "pool": pool.address,
                "pool_data": base64.b64encode(pool.pool_data).decode(),
                "programs": list(pool.programs),
                "nft_mint": intent.positionAddress,
                "nft_program": nft_program,
                "position_data": base64.b64encode(data).decode(),
                "reward_programs": [
                    pool.snapshot.get(m, "reward mint")[0] for m in reward_mints
                ],
                "slot": pool.snapshot.slot,
                **q,
            },
        )


def _deposit(d: dict) -> tuple:
    return (d["base_is_0"], d["liquidity"], d["max_0"], d["max_1"])


def _position(d: dict) -> tuple:
    return (d["nft_mint"], d["nft_program"], base64.b64decode(d["position_data"]))


def pool_info(pool: ClmmPool) -> dict[str, Any]:
    """The pool as Gateway's ``ClmmPoolInfo`` names it, but its fee and vault
    holdings (``raydium_clmm_pools.pool_info`` adds them): its mints, the price
    of token 0 in token 1 and the active tick (``activeBinId``)."""
    s = pool.state
    return {
        "address": pool.address,
        "baseTokenAddress": s["token_mint_0"],
        "quoteTokenAddress": s["token_mint_1"],
        "price": pool_price(s),
        "activeBinId": s["tick_current"],
    }


REGISTRY.register(RaydiumClmm())


# ── reads, in the position-info shape ────────────────────────────────────────

TOKEN_PROGRAMS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", TOKEN_2022_PROGRAM)


async def _held_nfts(rpc: Rpc, wallet: str) -> list[str]:
    """The mints ``wallet`` holds exactly one of, at zero decimals."""
    mints = []
    for program in TOKEN_PROGRAMS:
        result = await rpc.call(
            "getTokenAccountsByOwner",
            [
                wallet,
                {"programId": program},
                {"encoding": "jsonParsed", "commitment": "confirmed"},
            ],
        )
        for row in result["value"]:
            info = row["account"]["data"]["parsed"]["info"]
            amount = info["tokenAmount"]
            if amount["decimals"] == 0 and amount["amount"] == "1":
                mints.append(info["mint"])
    return mints


async def _describe(
    rpc: Rpc, positions: list[tuple[str, bytes]]
) -> list[dict[str, Any]]:
    """Each ``(nft mint, position data)`` as a CLMM ``position-info``:
    range and price in token units, amounts and uncollected fees."""
    out = []
    for nft_mint, data in positions:
        position = native.raydium_clmm_position(data)
        first = await read_pool(rpc, position["pool_id"])
        spacing = first.state["tick_spacing"]
        starts = tuple(
            dict.fromkeys(
                native.raydium_clmm_tick_array_start(t, spacing)
                for t in (position["tick_lower_index"], position["tick_upper_index"])
            )
        )
        pool = await read_pool(rpc, position["pool_id"], starts)
        s = pool.state
        q = native.raydium_clmm_quote_withdraw(
            pool.quote_accounts, pool.snapshot.epoch, data, position["liquidity"], 0
        )
        d0, d1 = s["mint_decimals_0"], s["mint_decimals_1"]
        with localcontext() as c:
            c.prec = 60
            sqrt = Decimal(s["sqrt_price_x64"]) / Decimal(2) ** 64
            price = sqrt * sqrt * Decimal(10) ** (d0 - d1)
        out.append(
            {
                "address": nft_mint,
                "poolAddress": position["pool_id"],
                "baseTokenAddress": s["token_mint_0"],
                "quoteTokenAddress": s["token_mint_1"],
                "lowerPrice": float(
                    price_at_tick(position["tick_lower_index"], d0, d1)
                ),
                "upperPrice": float(
                    price_at_tick(position["tick_upper_index"], d0, d1)
                ),
                "price": float(price),
                "baseTokenAmount": float(units(q["amount_0"], d0)),
                "quoteTokenAmount": float(units(q["amount_1"], d1)),
                "baseFeeAmount": float(units(q["fees_0"], d0)),
                "quoteFeeAmount": float(units(q["fees_1"], d1)),
                "lowerBinId": position["tick_lower_index"],
                "upperBinId": position["tick_upper_index"],
            }
        )
    return out


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    """``wallet``'s Raydium CLMM positions, found from the position NFTs it
    holds (SPL Token or Token-2022), each as :func:`position_info` shows it."""
    mints = await _held_nfts(rpc, wallet)
    addresses = [native.raydium_clmm_address("position", m, 0) for m in mints]
    snap = await read_accounts(rpc, addresses) if addresses else None
    found = [
        (mint, snap.accounts[address][1])
        for mint, address in zip(mints, addresses)
        if snap is not None
        and snap.accounts.get(address) is not None
        and snap.accounts[address][0] == PROGRAM_ID
    ]
    return await _describe(rpc, found)


async def position_info(rpc: Rpc, nft_mint: str) -> dict[str, Any]:
    """One position, by its NFT's mint, as a ``position-info``."""
    address = native.raydium_clmm_address("position", nft_mint, 0)
    snap = await read_accounts(rpc, [address])
    account = snap.accounts.get(address)
    if account is None or account[0] != PROGRAM_ID:
        raise IntentError(f"{nft_mint} is not an open Raydium CLMM position")
    (row,) = await _describe(rpc, [(nft_mint, account[1])])
    return row
