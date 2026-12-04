"""Meteora DLMM Pro: swaps in a named pool, liquidity positions and limit orders.

DLMM Pro (program 0.1.0, beta) is Meteora's tick-based concentrated-liquidity
AMM with in-pool limit orders. Python reads the accounts (the pool, its bitmap
extension, the tick arrays a swap crosses, the mints, the owner's token
accounts, the Clock) and hands them to Rust (``condor_tx_py.meteora_dlmm_pro_*``),
which quotes with the program's own swap loop (Meteora's ``dlmm-pro-commons``)
and builds the instructions.

- A swap is one transaction (``swap``), exact in only: the program has no
  exact-out swap, so a BUY is refused.
- A position is a Token-2022 NFT whose account holds 1 to 45 ranges. It is
  named by its NFT's mint. An open makes a one-range position ``[lower tick,
  upper tick)`` and deposits into it in one transaction, which the new mint
  signs. An add takes a one-range position; a remove, collect or close takes
  any. A close withdraws everything, claims and burns the NFT in one
  transaction.
- A limit order is one token on 1 to 25 ticks of one side, also a Token-2022
  NFT named by its mint: an ask of the base token above the pool's tick, a
  bid of the quote token at or below it. A fill is paid only on cancel: a
  cancel pays what is unfilled, what filled and the maker's fee share, and
  closes the order, in one transaction.
- Fees do not compound: a collect refreshes the position and claims.
- A mint with a transfer hook is refused by the native build.

The program can change while it is in beta: the native crate pins the commons
commit it was built against.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Any, ClassVar, Mapping, Optional

import condor_tx_py as native
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.accounts import TOKEN_PROGRAMS, Account
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.intents import (
    Intent,
    IntentError,
    LimitOrder,
    Liquidity,
    NothingToClaim,
    OpenProPosition,
    ProPosition,
    SetProDelegate,
    Swap,
    in_bps,
    raw_units,
)
from hummingbot.connector.gateway.solana.ix import to_solders

NAME = "meteora_pro_clmm"
PROGRAM = "dPro1D5wiqnGMH8vMDG23jh35btTHoWdyqXjqkqxe8n"
CLOCK = "SysvarC1ock11111111111111111111111111111111"
#: Tick arrays holding liquidity that a swap quote reads ahead (the SDK's
#: ``maxTickArrays`` default). A swap that needs more is refused, not cut.
SWAP_TICK_ARRAYS = 3
#: ``sqrt_price`` is Q64.64.
_Q64 = Decimal(2) ** 64

AccountTuple = tuple[str, str, bytes]


class DlmmProError(IntentError):
    """A DLMM Pro intent that cannot be quoted or built as asked."""


#: A tick is 0.01%: tick ``i`` prices token Y per token X at ``1.0001^i``, in raw units.
_TICK_BASE = Decimal("1.0001")
#: The program's first and last tick.
MAX_TICK = 443636
#: The PDA that holds every pool's reserves.
POOL_AUTHORITY = "FSUXyUKbTJ4A5Ccz5M6Uo4J2myc3RsDKTPU9vZwyeXru"
#: The Token-2022 program: position and limit-order NFTs are its mints.
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


def price_at_tick(tick: int, decimals_x: int, decimals_y: int) -> Decimal:
    """Token Y per token X, in token units, at ``tick``."""
    with localcontext() as ctx:
        ctx.prec = 40
        return _TICK_BASE ** tick * Decimal(10) ** (decimals_x - decimals_y)


def tick_at_price(price: Decimal, decimals_x: int, decimals_y: int, spacing: int, up: bool) -> int:
    """The pool's tick at ``price`` (token units): the multiple of ``spacing``
    at or below it, or with ``up`` at or above it."""
    if price <= 0:
        raise DlmmProError(f"a price is above zero, not {price}")
    with localcontext() as ctx:
        ctx.prec = 40
        exact = (price / Decimal(10) ** (decimals_x - decimals_y)).ln() / _TICK_BASE.ln()
        steps = (exact / spacing).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    tick = int(steps) * spacing
    if abs(tick) > MAX_TICK:
        raise DlmmProError(f"price {price} is off the pool's grid (tick {tick})")
    return tick


def price_of(sqrt_price: int, decimals_x: int, decimals_y: int) -> Decimal:
    """Token Y per token X, in token units, at a Q64.64 ``sqrt_price``."""
    root = Decimal(sqrt_price) / _Q64
    return root * root * Decimal(10) ** (decimals_x - decimals_y)


class Snapshot:
    """Accounts read so far, as Rust takes them."""

    def __init__(self) -> None:
        self.found: dict[str, Optional[Account]] = {}

    async def read(self, rpc, keys: list[str]) -> None:
        wanted = [k for k in dict.fromkeys(keys) if k not in self.found]
        if wanted:
            _, found = await accounts.read(rpc, wanted)
            self.found |= found

    def get(self, key: str) -> Optional[Account]:
        return self.found.get(key)

    def need(self, key: str, what: str) -> Account:
        account = self.found.get(key)
        if account is None:
            raise DlmmProError(f"{what} {key} does not exist")
        return account

    def tuples(self) -> list[AccountTuple]:
        return [(k, a.owner, a.data) for k, a in self.found.items() if a is not None]

    def epoch(self) -> int:
        return int.from_bytes(self.need(CLOCK, "the Clock sysvar").data[16:24], "little")


async def read_pool(rpc, snapshot: Snapshot, pool: str, owner: Optional[str] = None) -> dict:
    """The pool, the Clock, its bitmap extension, its mints and (with
    ``owner``) the owner's token accounts for them, into ``snapshot``."""
    await snapshot.read(rpc, [pool, CLOCK])
    account = snapshot.need(pool, "pool")
    if account.owner != PROGRAM:
        raise DlmmProError(f"{pool} is not a Meteora DLMM Pro pool (owner {account.owner})")
    info = native.meteora_dlmm_pro_pool(pool, account.owner, account.data)
    mints = [info["token_x_mint"], info["token_y_mint"]]
    extra = [info["bitmap_extension"]] if info["bitmap_extension"] else []
    atas = [native.ata_address(owner, m, p) for m in mints for p in TOKEN_PROGRAMS] if owner else []
    await snapshot.read(rpc, [*mints, *extra, *atas])
    return info


def decimals(snapshot: Snapshot, mint: str) -> int:
    return accounts.mint(mint, snapshot.need(mint, "mint"), snapshot.epoch()).decimals


def _built(ixs, label: str, signer: Optional[Keypair] = None, created: Optional[str] = None) -> Built:
    """One transaction of the native build's instructions. ``signer`` is the
    new NFT mint it makes, answered as ``created`` (position or order)."""
    step = Step(instructions=[to_solders(ix) for ix in ixs], signers=[signer] if signer else [], label=label)
    return Built(steps=[step], created={created: str(signer.pubkey())} if signer and created else {})


def _caps(intent: Liquidity, dx: int, dy: int) -> tuple[int, int]:
    """A deposit's raw caps: a side it does not name is zero."""
    base, quote = intent.baseTokenAmount, intent.quoteTokenAmount
    return (
        0 if base is None else raw_units(base, dx, "baseTokenAmount"),
        0 if quote is None else raw_units(quote, dy, "quoteTokenAmount"),
    )


def _deposits(x: str, y: str, need_x: int, need_y: int, slippage_bps: int) -> dict[str, int]:
    """The most a deposit takes of each mint: what it needs plus its slippage."""
    padded = {x: need_x * (10_000 + slippage_bps) // 10_000, y: need_y * (10_000 + slippage_bps) // 10_000}
    return {mint: amount for mint, amount in padded.items() if amount > 0}


def open_ticks(intent: Liquidity, info: dict, dx: int, dy: int) -> tuple[int, int]:
    """An open's range ``[lower tick, upper tick)``: its indexes as given, or
    its prices on the pool's grid (the lower at or below its price, the upper
    at or above). An edge left to the pool's price is the grid tick that keeps
    the deposit one-sided: at or below the pool's tick for a quote-only
    range, the next one above it for a base-only range."""
    spacing, current = info["tick_spacing"], info["tick_current_id"]
    if intent.by_index:
        lower, upper = intent.lower_index, intent.upper_index
    else:
        at = current // spacing * spacing
        lower = (
            at + spacing if intent.from_price == "lowerPrice"
            else tick_at_price(intent.lowerPrice, dx, dy, spacing, up=False)
        )
        upper = (
            at if intent.from_price == "upperPrice"
            else tick_at_price(intent.upperPrice, dx, dy, spacing, up=True)
        )
    if lower >= upper:
        raise DlmmProError(f"the range's lower tick ({lower}) must be below its upper tick ({upper})")
    return lower, upper


#: What each position build is called in the answer's steps.
LABELS = {
    "deposit": "add liquidity", "expand": "add ranges", "remove": "remove liquidity",
    "collect": "collect fees", "close": "close position", "remove_ranges": "remove ranges",
}


def _raw_range(r, dx: int, dy: int) -> tuple[int, int, int, int]:
    return (
        r.lowerTick, r.upperTick,
        raw_units(r.baseTokenAmount, dx, "a range's baseTokenAmount"),
        raw_units(r.quoteTokenAmount, dy, "a range's quoteTokenAmount"),
    )


def _fund(pool: str, snapshot: "Snapshot", ranges: list) -> list[tuple[str, int, int]]:
    """Each range's ``(liquidity, raw X, raw Y)`` at the pool's price."""
    funded = []
    for lower, upper, cap_x, cap_y in ranges:
        try:
            funded.append(native.meteora_dlmm_pro_liquidity(pool, snapshot.tuples(), lower, upper, cap_x, cap_y))
        except Exception as e:
            raise DlmmProError(f"range [{lower}, {upper}): {e}") from None
    return funded


def _holds(account: Optional[Account]) -> bool:
    """Whether a token account holds one token (an NFT)."""
    return account is not None and int.from_bytes(account.data[64:72], "little") == 1


async def position_owner(rpc, snapshot: "Snapshot", mint: str, signer: str, owner: Optional[str] = None) -> str:
    """Who owns the NFT ``mint``: ``signer`` when it holds it; else its
    holder (``owner`` when given, else found on chain), who must have
    approved ``signer`` as the NFT account's delegate."""
    mine = native.ata_address(signer, mint, TOKEN_2022)
    await snapshot.read(rpc, [mine])
    if _holds(snapshot.get(mine)):
        return signer
    if owner is not None:
        holders = [native.ata_address(owner, mint, TOKEN_2022)]
    else:
        largest = await rpc.call("getTokenLargestAccounts", [mint, {"commitment": "confirmed"}])
        holders = [row["address"] for row in largest["value"] if row["amount"] == "1"]
    await snapshot.read(rpc, holders)
    holders = [h for h in holders if _holds(snapshot.get(h))]
    if not holders:
        raise DlmmProError(
            f"{owner or 'nobody'} holds {mint}" + ("" if owner else ": the position is closed or never opened")
            if owner is None else f"{owner} does not hold {mint}"
        )
    data = snapshot.need(holders[0], "the NFT account").data
    owner = str(Pubkey.from_bytes(data[32:64]))
    delegate = str(Pubkey.from_bytes(data[76:108])) if int.from_bytes(data[72:76], "little") else None
    if holders[0] != native.ata_address(owner, mint, TOKEN_2022):
        raise DlmmProError(f"{mint} is held outside its owner's associated account ({holders[0]})")
    if delegate != signer:
        raise DlmmProError(
            f"{signer} neither holds {mint} nor is its approved delegate: {owner} holds it"
            + (f" and approved {delegate}" if delegate else " and approved no delegate")
        )
    return owner


async def read_position(rpc, snapshot: Snapshot, mint: str, owner: Optional[str] = None) -> tuple[str, dict]:
    """The position of the NFT ``mint``: its pool's address and its view,
    with the pool, its mints, the position's tick arrays (so its fees are
    known) and, with ``owner``, the owner's token accounts and NFT account in
    ``snapshot``."""
    address = native.meteora_dlmm_pro_position_address(mint)
    await snapshot.read(rpc, [address])
    account = snapshot.get(address)
    if account is None or account.owner != PROGRAM:
        raise DlmmProError(f"{mint} is not an open Meteora DLMM Pro position (closed, or never opened)")
    pool = native.meteora_dlmm_pro_position_pool(account.data)
    await read_pool(rpc, snapshot, pool, owner)
    if owner:
        await snapshot.read(rpc, [native.ata_address(owner, mint, TOKEN_2022)])
    view = native.meteora_dlmm_pro_position(pool, snapshot.tuples(), mint)
    ticks = [t for _, lower, upper, *_ in view["slots"] for t in (lower, upper)]
    if ticks:
        await snapshot.read(rpc, native.meteora_dlmm_pro_tick_arrays(pool, snapshot.tuples(), ticks))
        view = native.meteora_dlmm_pro_position(pool, snapshot.tuples(), mint)
    return pool, view


async def read_order(rpc, snapshot: Snapshot, mint: str, owner: Optional[str] = None) -> tuple[str, list]:
    """The limit order of the NFT ``mint``: its pool's address and its legs
    ``(tick, is ask, raw amount placed)``, with what a cancel reads in ``snapshot``."""
    address = native.meteora_dlmm_pro_order_address(mint)
    await snapshot.read(rpc, [address])
    account = snapshot.get(address)
    if account is None or account.owner != PROGRAM:
        raise DlmmProError(f"{mint} is not an open Meteora DLMM Pro limit order (closed, or never opened)")
    pool = native.meteora_dlmm_pro_order_pool(account.data)
    await read_pool(rpc, snapshot, pool, owner)
    if owner:
        await snapshot.read(rpc, [native.ata_address(owner, mint, TOKEN_2022)])
    _, legs = native.meteora_dlmm_pro_order(snapshot.tuples(), mint)
    if legs:
        await snapshot.read(rpc, native.meteora_dlmm_pro_tick_arrays(pool, snapshot.tuples(), [t for t, _, _ in legs]))
    return pool, legs


class MeteoraDlmmPro:
    """The Meteora DLMM Pro adapter."""

    name: ClassVar[str] = NAME
    program_ids: ClassVar[Mapping[str, str]]
    discriminators: ClassVar[Mapping[str, Mapping[bytes, str]]]

    #: A position spans a tick range; a deposit takes no strategy (shapes are
    #: built from several ranges instead, through OpenProPosition).
    takes_range: ClassVar[bool] = True
    takes_strategy: ClassVar[bool] = False

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, LimitOrder):
            if intent.action == "open":
                return await self._quote_order_open(intent, ctx)
            return await self._quote_order_cancel(intent, ctx)
        if isinstance(intent, SetProDelegate):
            return await self._quote_delegate(intent, ctx)
        if isinstance(intent, (OpenProPosition,)) or (isinstance(intent, Liquidity) and intent.action == "open"):
            return await self._quote_open(intent, ctx)
        if isinstance(intent, (Liquidity, ProPosition)):
            return await self._quote_position(intent, ctx)
        raise DlmmProError(f"{NAME} does not build a {type(intent).__name__}")

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        if quote.adapter != NAME:
            raise DlmmProError(f"a quote from {quote.adapter} cannot be built by {NAME}")
        d = quote.details
        if isinstance(intent, Swap):
            ixs = native.meteora_dlmm_pro_swap(
                d["pool"], d["accounts"], intent.owner, d["swap_for_y"], d["amount"], d["threshold"], d["tick_arrays"]
            )
            return _built(ixs, "swap")
        if isinstance(intent, LimitOrder):
            if intent.action == "open":
                mint = Keypair()
                ixs = native.meteora_dlmm_pro_order_open(
                    d["pool"], d["accounts"], intent.owner, str(mint.pubkey()), d["is_ask"], d["legs"]
                )
                return _built(ixs, "open limit order", mint, "order")
            ixs = native.meteora_dlmm_pro_order_cancel(d["pool"], d["accounts"], intent.owner, d["order"])
            return _built(ixs, "cancel limit order")
        if isinstance(intent, SetProDelegate):
            ixs = native.meteora_dlmm_pro_set_delegate(
                intent.owner, intent.address, intent.isOrder, intent.delegate, intent.mask
            )
            return _built(ixs, "set delegate")
        if d["kind"] == "open":
            mint = Keypair()
            ixs, _ = native.meteora_dlmm_pro_open(
                d["pool"], d["accounts"], intent.owner, str(mint.pubkey()), d["ranges"], d["slippage_bps"]
            )
            return _built(ixs, "open position", mint, "position")
        common = (d["pool"], d["accounts"], d["owner"], intent.owner, d["position"])
        kind = d["kind"]
        if kind == "deposit":
            ixs, _ = native.meteora_dlmm_pro_deposit(*common, d["deposits"], d["slippage_bps"])
        elif kind == "expand":
            ixs, _ = native.meteora_dlmm_pro_expand(*common, d["ranges"], d["slippage_bps"])
        else:
            ixs = native.meteora_dlmm_pro_position_action(*common, kind, d.get("bps", 0), d.get("slots"))
        return _built(ixs, LABELS[kind])

    # --- liquidity -----------------------------------------------------------

    async def _quote_open(self, intent, ctx: Context) -> Quote:
        pool = intent.poolAddress
        snapshot = Snapshot()
        info = await read_pool(ctx.rpc, snapshot, pool, intent.owner)
        x, y = info["token_x_mint"], info["token_y_mint"]
        dx, dy = decimals(snapshot, x), decimals(snapshot, y)
        if isinstance(intent, OpenProPosition):
            ranges = [_raw_range(r, dx, dy) for r in intent.ranges]
        else:
            lower, upper = open_ticks(intent, info, dx, dy)
            cap_x, cap_y = _caps(intent, dx, dy)
            ranges = [(lower, upper, cap_x, cap_y)]
        await snapshot.read(ctx.rpc, native.meteora_dlmm_pro_tick_arrays(
            pool, snapshot.tuples(), [t for r in ranges for t in r[:2]]
        ))
        funded = _fund(pool, snapshot, ranges)
        bps = in_bps(intent.slippagePct)
        need_x, need_y = sum(f[1] for f in funded), sum(f[2] for f in funded)
        return Quote(
            adapter=NAME,
            details={
                "kind": "open", "pool": pool, "accounts": snapshot.tuples(), "ranges": ranges,
                "lower": min(r[0] for r in ranges), "upper": max(r[1] for r in ranges),
                "slippage_bps": bps, "funded": funded, "amount_x": need_x, "amount_y": need_y,
            },
            deposits=_deposits(x, y, need_x, need_y, bps),
        )

    async def _quote_position(self, intent, ctx: Context) -> Quote:
        """An action on an open position, by its owner or a delegate."""
        mint = intent.positionAddress
        snapshot = Snapshot()
        owner = await position_owner(ctx.rpc, snapshot, mint, intent.owner, getattr(intent, "ownerAddress", None))
        pool, view = await read_position(ctx.rpc, snapshot, mint, owner)
        await read_pool(ctx.rpc, snapshot, pool, intent.owner)
        info = native.meteora_dlmm_pro_pool(pool, PROGRAM, snapshot.need(pool, "pool").data)
        x, y = info["token_x_mint"], info["token_y_mint"]
        dx, dy = decimals(snapshot, x), decimals(snapshot, y)
        details: dict[str, Any] = {"pool": pool, "position": mint, "owner": owner}
        deposits: dict[str, int] = {}
        slots = {s[0]: s for s in view["slots"]}
        action = intent.action
        if action in ("add", "deposit", "add_ranges"):
            if action == "add":
                if len(slots) != 1:
                    raise DlmmProError(
                        f"position {mint} has {len(slots)} ranges: an add takes a one-range position; "
                        "deposit into chosen slots with clmm_pro_deposit"
                    )
                cap_x, cap_y = _caps(intent, dx, dy)
                chosen = [(next(iter(slots)), cap_x, cap_y)]
            elif action == "deposit":
                chosen = [
                    (d.slot, raw_units(d.baseTokenAmount, dx, "baseTokenAmount"),
                     raw_units(d.quoteTokenAmount, dy, "quoteTokenAmount"))
                    for d in intent.deposits
                ]
            if action == "add_ranges":
                ranges = [_raw_range(r, dx, dy) for r in intent.ranges]
                await snapshot.read(ctx.rpc, native.meteora_dlmm_pro_tick_arrays(
                    pool, snapshot.tuples(), [t for r in ranges for t in r[:2]]
                ))
                details |= {"kind": "expand", "ranges": ranges}
            else:
                missing = [c[0] for c in chosen if c[0] not in slots]
                if missing:
                    raise DlmmProError(f"position {mint} has no slot {missing}: its slots are {sorted(slots)}")
                ranges = [(slots[i][1], slots[i][2], cx, cy) for i, cx, cy in chosen]
                details |= {"kind": "deposit", "deposits": chosen}
            funded = _fund(pool, snapshot, ranges)
            bps = in_bps(intent.slippagePct)
            need_x, need_y = sum(f[1] for f in funded), sum(f[2] for f in funded)
            details |= {"slippage_bps": bps, "funded": funded, "amount_x": need_x, "amount_y": need_y}
            deposits = _deposits(x, y, need_x, need_y, bps)
        elif action in ("remove", "withdraw"):
            pct = intent.percentageToRemove if action == "remove" else intent.percentage
            details |= {"kind": "remove", "bps": int(pct * 100)}
            if action == "withdraw":
                details["slots"] = list(intent.slots)
        elif action == "remove_ranges":
            details |= {"kind": "remove_ranges", "slots": list(intent.slots)}
        elif action == "collect":
            if view["fees"] == (0, 0):
                raise NothingToClaim(f"position {mint} has no fees to collect")
            details["kind"] = "collect"
        elif action == "close":
            details["kind"] = "close"
        else:
            raise DlmmProError(f"{NAME} does not build a position {action}")
        details["accounts"] = snapshot.tuples()
        return Quote(adapter=NAME, details=details, deposits=deposits)

    async def _quote_delegate(self, intent: SetProDelegate, ctx: Context) -> Quote:
        snapshot = Snapshot()
        nft = native.ata_address(intent.owner, intent.address, TOKEN_2022)
        await snapshot.read(ctx.rpc, [nft])
        if not _holds(snapshot.get(nft)):
            raise DlmmProError(f"{intent.owner} does not hold {intent.address}: only its owner sets a delegate")
        return Quote(adapter=NAME, details={})

    # --- limit orders --------------------------------------------------------

    async def _quote_order_open(self, intent: LimitOrder, ctx: Context) -> Quote:
        pool = intent.poolAddress
        snapshot = Snapshot()
        info = await read_pool(ctx.rpc, snapshot, pool, intent.owner)
        x, y = info["token_x_mint"], info["token_y_mint"]
        dx, dy = decimals(snapshot, x), decimals(snapshot, y)
        is_ask = intent.side == "SELL"
        mint, places = (x, dx) if is_ask else (y, dy)
        legs = []
        for level in intent.levels:
            if level.tick is not None:
                tick = level.tick
            else:
                # An ask rests on the first tick at or above its price, a bid at or below.
                tick = tick_at_price(level.price, dx, dy, info["tick_spacing"], up=is_ask)
            amount = raw_units(level.amount, places, "a level's amount")
            if amount <= 0:
                raise DlmmProError(f"{level.amount} is less than one raw unit of {mint}")
            legs.append((tick, amount))
        legs.sort()
        await snapshot.read(ctx.rpc, native.meteora_dlmm_pro_tick_arrays(pool, snapshot.tuples(), [t for t, _ in legs]))
        return Quote(
            adapter=NAME,
            details={"pool": pool, "accounts": snapshot.tuples(), "is_ask": is_ask, "legs": legs,
                     "prices": [str(price_at_tick(t, dx, dy)) for t, _ in legs]},
            deposits={mint: sum(a for _, a in legs)},
        )

    async def _quote_order_cancel(self, intent: LimitOrder, ctx: Context) -> Quote:
        snapshot = Snapshot()
        pool, _ = await read_order(ctx.rpc, snapshot, intent.orderAddress, intent.owner)
        if not snapshot.get(native.ata_address(intent.owner, intent.orderAddress, TOKEN_2022)):
            raise DlmmProError(f"{intent.owner} does not hold limit order {intent.orderAddress}")
        return Quote(adapter=NAME, details={"pool": pool, "order": intent.orderAddress, "accounts": snapshot.tuples()})

    # --- swaps ---------------------------------------------------------------

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise DlmmProError("a Meteora DLMM Pro swap names its poolAddress: the module does not look pools up")
        if not intent.exactIn:
            raise DlmmProError(
                "Meteora DLMM Pro swaps are exact in only: a BUY (exact out) cannot be built. "
                "Sell the quote token for the base token instead"
            )
        pool = intent.poolAddress
        snapshot = Snapshot()
        info = await read_pool(ctx.rpc, snapshot, pool, intent.owner)
        x, y = info["token_x_mint"], info["token_y_mint"]
        if {intent.tokenIn, intent.tokenOut} != {x, y}:
            raise DlmmProError(f"pool {pool} trades {x} and {y}, not {intent.tokenIn} for {intent.tokenOut}")
        swap_for_y = intent.tokenIn == x
        arrays = native.meteora_dlmm_pro_swap_tick_arrays(pool, snapshot.tuples(), swap_for_y, SWAP_TICK_ARRAYS)
        if not arrays:
            raise DlmmProError(f"pool {pool} holds no liquidity on the side this swap takes")
        await snapshot.read(ctx.rpc, arrays)
        amount = raw_units(intent.amount, decimals(snapshot, intent.tokenIn), "the amount")
        if amount <= 0:
            raise DlmmProError(f"{intent.amount} is less than one raw unit of {intent.tokenIn}")
        q = native.meteora_dlmm_pro_quote(pool, snapshot.tuples(), swap_for_y, amount, arrays, intent.owner)
        if q["amount_left"] > 0:
            raise DlmmProError(
                f"pool {pool} fills only {q['consumed_in']} of {amount} raw units within "
                f"{SWAP_TICK_ARRAYS} tick arrays: the swap is too large for its liquidity"
            )
        threshold = q["received"] * (10_000 - in_bps(intent.slippagePct)) // 10_000
        details: dict[str, Any] = {
            "pool": pool,
            "accounts": snapshot.tuples(),
            "swap_for_y": swap_for_y,
            "amount": amount,
            "threshold": threshold,
            "tick_arrays": arrays,
            "fee": q["lp_fee"] + q["limit_order_fee"] + q["protocol_fee"],
            "lp_fee": q["lp_fee"],
            "limit_order_fee": q["limit_order_fee"],
            "protocol_fee": q["protocol_fee"],
            "start_tick_id": info["tick_current_id"],
            "end_tick_id": q["next_tick_id"],
        }
        return Quote(adapter=NAME, details=details, in_amount=amount, out_amount=q["received"], min_out=threshold)


def _declare() -> None:
    if not hasattr(native, "meteora_dlmm_pro_declaration"):
        raise ImportError(
            "the installed condor_tx_py predates the DLMM Pro connector: rebuild it with `make install` "
            "(or `uv sync --reinstall-package condor-tx-py`)"
        )
    program, named = native.meteora_dlmm_pro_declaration()
    if program != PROGRAM:
        raise RuntimeError(f"the native DLMM Pro build is for program {program}, not {PROGRAM}")
    MeteoraDlmmPro.program_ids = {program: "Meteora DLMM Pro"}
    MeteoraDlmmPro.discriminators = {program: {bytes(d): n for d, n in named}}


_declare()
ADAPTER = REGISTRY.register(MeteoraDlmmPro())
