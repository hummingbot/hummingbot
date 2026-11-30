"""Meteora DLMM: swaps in a named pool and liquidity positions.

Python reads the accounts (the pool, its bitmap extension, the bin arrays, the
mints, the owner's token accounts, a position, the Clock, any transfer-hook
accounts) and hands them to Rust (``condor_tx_py.meteora_dlmm_*``), which
quotes and builds exactly as ``@meteora-ag/dlmm`` 1.7.5 does.

- A swap is one transaction (``swap2`` / ``swap_exact_out2``).
- An open is at most :data:`MAX_OPEN_BINS` (70) bins: one position in one
  transaction. A wider range is refused (:func:`check_width`). Only an open
  whose one transaction does not fit (bin arrays and transfer-hook accounts
  past the size limit) is the position created on its own, then funded in a
  transaction after it.
- The build of a wider open is kept, unused while the limit holds (INV-59
  studies a wider single position): one position per bin array the range
  covers (70 bins each), each created and funded in its own transaction.
- An add, remove, collect or close is one transaction when it fits, as
  Meteora's app claims a 101-bin position in one. A wider one takes the
  fewest transactions of at most :data:`CLAIM_BINS_PER_TRANSACTION`,
  :data:`REMOVE_BINS_PER_TRANSACTION`, :data:`CLOSE_BINS_PER_TRANSACTION` or
  :data:`ADD_BINS_PER_TRANSACTION` bins (measured limits). A remove, collect
  or close has one instruction per 70 bins; an add is cut at its bin arrays,
  not every 70 bins, so no transaction gets a sliver of a token. The close of
  a position that holds no liquidity is only claims: it is cut at the claim
  width. A close of several transactions (its removes, or the claims of a
  position that holds only fees) closes the position in a last transaction of
  its own, marked ``after_previous``: it closes only once they land, and its
  cost is measured then.

The platform fee is a transfer the pipeline appends: on a swap, of the input;
on an open or add, of each token deposited, in that token.
Price-to-bin conversion follows the SDK's ``getBinIdFromPrice`` in decimal.js
(20 significant digits, half up) so a range lands on the bins the SDK picks.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import time
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from typing import Any, ClassVar, Mapping, Optional

import condor_tx_py as native
from solders.keypair import Keypair

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.accounts import TOKEN_PROGRAMS, Account
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.intents import (
    STRATEGY_TYPES,
    Intent,
    IntentError,
    Liquidity,
    Swap,
    check_on_grid,
    in_bps,
    raw_units,
    slippage_bps_of,
)
from hummingbot.connector.gateway.solana.ix import to_solders


def raw(amount: Decimal, decimals: int) -> int:
    """A token-unit amount in raw units of ``decimals``, rounded down."""
    return raw_units(amount, decimals, "the amount")


NAME = "meteora_clmm"
PROGRAM = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
CLOCK = "SysvarC1ock11111111111111111111111111111111"
#: Bin arrays a swap quote reads ahead (the SDK's ``getBinArrayForSwap``).
SWAP_BIN_ARRAYS = 4
#: One transaction holds a position of at most this many bins when it opens
#: one; an add, remove, collect or close that does not fit is cut down to it.
BINS_PER_TRANSACTION = 70
# The most bins one transaction of an action on an existing position covers,
# measured on a mainnet fork (2026-10-03, INV-81) through the whole pipeline:
# memo, references, platform fee, compute budget, no lookup table. A
# transaction is at most 1,232 bytes and 1,400,000 compute units; each limit
# keeps the most compute units measured under 80% of that. An action wider
# than its limit takes the fewest transactions of that many bins; one that is
# still too large in bytes (transfer hooks, rewards, another fee owner) is
# built again with 70 bins fewer per transaction (:func:`_smaller`).
#: A claim: one ``ClaimFee2`` per 70 bins. 101 bins: 926 bytes, 163,000 CU.
#: 350 bins (5 instructions): 1,147 to 1,184 bytes, up to 1,101,000 CU.
#: 420 bins: 1,246 bytes, too large. The close of a position that holds only
#: fees is these claims and the close: 350 bins, 1,198 bytes and 359,769 CU on
#: a mainnet fork (2026-10-04, INV-110).
CLAIM_BINS_PER_TRANSACTION = 350
#: A remove: one ``RemoveLiquidityByRange2`` per 70 bins. 101 bins: 963
#: bytes, 443,000 CU. 140 bins: up to 996 bytes, 846,000 CU. 210 bins: up to
#: 1,074 bytes and 1,254,000 CU (90% of the limit). 280 bins: over the limit.
REMOVE_BINS_PER_TRANSACTION = 140
#: A close: a remove, a claim and each reward's claim per 70 bins. 101 bins:
#: 1,083 bytes, 559,000 CU. 140 bins: up to 1,117 bytes, 997,000 CU. 210
#: bins: 1,238 bytes, or over the compute limit.
CLOSE_BINS_PER_TRANSACTION = 140
#: An add: whole bin arrays, one ``RebalanceLiquidity`` over them. 101 bins
#: over 2 arrays: 1,181 bytes, 958,000 CU. 112 bins over 2 arrays: 1,213
#: bytes, 1,177,000 CU (84% of the limit). 140 bins over 3 arrays: 1,269
#: bytes, too large. One bin array (at most 70 bins): up to 1,157 bytes,
#: 692,000 CU.
ADD_BINS_PER_TRANSACTION = 105
#: The close of a position the transactions before it emptied, on its own:
#: 129,444 CU for a 1,400-bin position (the widest) on a mainnet fork
#: (2026-10-04, INV-107). It is measured again once they land; a card not
#: built again then is sent with this limit.
CLOSE_COMPUTE_UNITS = 200_000
BINS_PER_ACTION = {
    "add": ADD_BINS_PER_TRANSACTION,
    "remove": REMOVE_BINS_PER_TRANSACTION,
    "collect": CLAIM_BINS_PER_TRANSACTION,
    "close": CLOSE_BINS_PER_TRANSACTION,
}
#: The most bins an open spans: one position, one transaction (the decision of
#: 2026-10-03). INV-59 studies a wider single position, which can raise it.
MAX_OPEN_BINS = 70
#: The program's last bin id each side of 0 (``MAX_BIN_ID`` of the DLMM program).
MAX_BIN_ID = 443636
#: The strategy a deposit that names no ``strategyType`` spreads by: Spot.
DEFAULT_STRATEGY = "spot"


def _strategy(intent: Liquidity) -> int:
    """The deposit's ``strategyType`` (:data:`hummingbot.connector.gateway.solana.intents.STRATEGY_TYPES`)."""
    if intent.strategyType is None:
        return STRATEGY_TYPES[DEFAULT_STRATEGY]
    return intent.strategyType


class DlmmError(IntentError):
    """A DLMM intent that cannot be quoted or built as asked."""


def _now() -> float:
    """Seconds since the epoch: the SDK quotes at ``Date.now() / 1000``."""
    return time.time()


def _new_position() -> Keypair:
    """A new position account's keypair: it signs its own creation."""
    return Keypair()


AccountTuple = tuple[str, str, bytes]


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

    def tuples(self) -> list[AccountTuple]:
        return [(k, a.owner, a.data) for k, a in self.found.items() if a is not None]

    def epoch(self) -> int:
        clock = self.found.get(CLOCK)
        if clock is None:
            raise DlmmError("the Clock sysvar was not read")
        return int.from_bytes(clock.data[16:24], "little")


def _decimals(snapshot: Snapshot, mint: str) -> int:
    account = snapshot.get(mint)
    if account is None:
        raise DlmmError(f"mint {mint} does not exist")
    return accounts.mint(mint, account, snapshot.epoch()).decimals


def _atas(owner: str, mints: list[str]) -> list[str]:
    """The owner's associated accounts for ``mints`` under both token programs:
    read both, and whichever exists is the one."""
    return [native.ata_address(owner, m, p) for m in mints for p in TOKEN_PROGRAMS]


async def _read_pool(rpc, snapshot: Snapshot, pool: str, owner: str) -> dict:
    """The pool, its bitmap extension, mints (with rewards'), the owner's token
    accounts and any transfer-hook accounts, into ``snapshot``."""
    await snapshot.read(rpc, [pool, CLOCK])
    account = snapshot.get(pool)
    if account is None:
        raise DlmmError(f"pool {pool} does not exist")
    if account.owner != PROGRAM:
        raise DlmmError(f"{pool} is not a Meteora DLMM pool (owner {account.owner})")
    info = native.meteora_dlmm_pool(pool, account.owner, account.data)
    mints = [info["token_x_mint"], info["token_y_mint"]]
    rewards = [m for m in info["reward_mints"] if m]
    await snapshot.read(
        rpc,
        [info["bitmap_extension"], *mints, *rewards, *_atas(owner, mints + rewards)],
    )
    hooks = native.meteora_dlmm_hook_accounts(pool, snapshot.tuples())
    if hooks:
        await snapshot.read(rpc, hooks)
    return info


#: Bins per bin array: the program's ``MAX_BIN_PER_ARRAY``.
BINS_PER_ARRAY = 70


def quoted_liquidity(quote: Quote, dx: int, dy: int, bin_step: int) -> list[dict]:
    """The pool's liquidity bin by bin across the bin arrays an open's quote
    read, each whole (the range's bins and the rest of their arrays), lowest
    price first, in token units: ``[{price, base_amount, quote_amount}]``, the
    base token X. Reads nothing: the arrays are in the quote's accounts, and a
    bin of an array that does not exist holds nothing."""
    d = quote.details
    low = d["min_bin_id"] // BINS_PER_ARRAY * BINS_PER_ARRAY
    high = d["max_bin_id"] // BINS_PER_ARRAY * BINS_PER_ARRAY + BINS_PER_ARRAY - 1
    return [
        {
            "price": float(bin_price(bin_id, bin_step, dx, dy)),
            "base_amount": float(Decimal(x).scaleb(-dx)),
            "quote_amount": float(Decimal(y).scaleb(-dy)),
        }
        for bin_id, x, y in native.meteora_dlmm_bins(
            d["pool"], d["accounts"], low, high
        )
    ]


def bin_price(bin_id: int, bin_step: int, dx: int, dy: int) -> Decimal:
    """Bin ``bin_id``'s price, quote per base: the SDK's
    ``getPriceOfBinByBinId`` × 10^(dx−dy), in decimal.js's 20 digits."""
    with localcontext() as c:
        c.prec, c.rounding = 20, ROUND_HALF_UP
        per_lamport = (Decimal(1) + Decimal(bin_step) / Decimal(10_000)) ** bin_id
        return per_lamport * Decimal(repr(10.0 ** (dx - dy)))


def autofill_spot(
    active_id: int,
    bin_step: int,
    amount: int,
    active_x: int,
    active_y: int,
    min_bin_id: int,
    max_bin_id: int,
    fill_y: bool,
) -> int:
    """What a spot deposit over ``[min_bin_id, max_bin_id]`` needs on the other
    side of ``amount`` raw units of one: the SDK's ``autoFillYByStrategy``
    (``fill_y``: ``amount`` is X) or ``autoFillXByStrategy`` for the spot
    strategy (@meteora-ag/dlmm 1.7.5, ISC), weighing every bin 1 and the
    active one by what it holds (``active_x``, ``active_y``), in decimal.js's
    20 digits. A range the price is not in needs nothing of the other side."""

    def price(bin_id: int) -> Decimal:
        return bin_price(bin_id, bin_step, 0, 0)

    with localcontext() as c:
        c.prec, c.rounding = 20, ROUND_HALF_UP
        weight_x = weight_y = Decimal(0)
        if min_bin_id <= active_id <= max_bin_id:
            p0 = price(active_id)
            if active_x == 0 and active_y == 0:
                weight_x, weight_y = Decimal(1) / (p0 * 2), Decimal(1) / 2
            else:
                x, y = Decimal(active_x), Decimal(active_y)
                if active_x:
                    weight_x = Decimal(1) / (p0 + y / x)
                if active_y:
                    weight_y = Decimal(1) / (1 + p0 * x / y)
            for bin_id in range(min_bin_id, max_bin_id + 1):
                if bin_id < active_id:
                    weight_y += 1
                elif bin_id > active_id:
                    weight_x += Decimal(1) / price(bin_id)
        else:
            for bin_id in range(min_bin_id, max_bin_id + 1):
                if bin_id < active_id:
                    weight_y += 1
                else:
                    weight_x += Decimal(1) / price(bin_id)
        given, other = (weight_x, weight_y) if fill_y else (weight_y, weight_x)
        k = Decimal(1) if given == 0 else Decimal(amount) / given
        return int((k * other).to_integral_value(rounding=ROUND_FLOOR))


def _range_price(bin_id: int, bin_step: int, dx: int, dy: int) -> float:
    """A position bound's price as the SDK reports it: the bin's price per
    lamport as a float, times 10^(dx−dy) in floating point."""
    return float(bin_price(bin_id, bin_step, 0, 0)) * 10.0 ** (dx - dy)


def _active_price(info: dict, dx: int, dy: int) -> Decimal:
    """The active bin's price, quote per base (``activeBin.pricePerToken``)."""
    return bin_price(info["active_id"], info["bin_step"], dx, dy)


def check_sides(
    price: Decimal,
    lower_price: Decimal,
    upper_price: Decimal,
    base: Optional[Decimal],
    quote: Optional[Decimal],
) -> None:
    """Refuse a deposit on a side its range does not take: a range above the
    price holds only the base token, one below it only the quote token."""
    if float(price) < float(lower_price) and (not base or quote):
        raise DlmmError(
            f"the price {price:.6g} is below the range: open it with the base token only"
        )
    if float(price) > float(upper_price) and (not quote or base):
        raise DlmmError(
            f"the price {price:.6g} is above the range: open it with the quote token only"
        )


def widest_open(bin_step: int) -> tuple[float, float]:
    """The widest open at ``bin_step``, in percent: how far its upper edge can
    be above its lower edge in :data:`MAX_OPEN_BINS` bins, and the ± around
    the active bin's price that stays in that many bins (the lower edge floors
    to its bin, the upper edge ceils)."""
    step = 1 + bin_step / 10_000
    last = MAX_OPEN_BINS - 1
    span = step**last - 1
    around = max(min(step**up - 1, 1 - step ** -(last - up)) for up in range(last))
    return span * 100, around * 100


def check_width(lower: int, upper: int, bin_step: int) -> None:
    """Refuse an open of more than :data:`MAX_OPEN_BINS` bins, before its bin
    arrays are read: the quote and the build refuse it
    alike, and say the widest range at the pool's bin step."""
    bins = upper - lower + 1
    if bins <= MAX_OPEN_BINS:
        return
    span, around = widest_open(bin_step)
    raise DlmmError(
        f"The range spans {bins} bins; a Meteora DLMM open is at most "
        f"{MAX_OPEN_BINS} bins (one position, one transaction). At this pool's "
        f"bin step of {bin_step} ({bin_step / 100:g}% a bin), the widest range has "
        f"its upper_price {span:.3g}% above its lower_price: about ±{around:.3g}% "
        "around the price. Narrow the range."
    )


def bin_id_from_price(
    price: Decimal, dx: int, dy: int, bin_step: int, lower: bool
) -> int:
    """The SDK's ``getBinIdFromPrice(toPricePerLamport(price))`` as the
    retired Gateway called it: the price as the JSON number it arrives as, per lamport, then
    log(price) / log(1 + bin_step/10000), floored for the lower bound and
    ceiled for the upper, in decimal.js's 20 digits."""
    with localcontext() as c:
        c.prec, c.rounding = 20, ROUND_HALF_UP
        per_lamport = Decimal(repr(float(price))) * Decimal(repr(10.0 ** (dy - dx)))
        per_lamport = Decimal(repr(float(per_lamport)))
        step = Decimal(1) + Decimal(bin_step) / Decimal(10_000)
        ratio = per_lamport.log10() / step.log10()
    return int(
        ratio.to_integral_value(rounding="ROUND_FLOOR" if lower else "ROUND_CEILING")
    )


def open_bins(
    intent: Liquidity, active_id: int, bin_step: int, dx: int, dy: int
) -> tuple[int, int]:
    """An open's first and last bin. A one-sided range that left out its
    inner edge (:attr:`Liquidity.from_price`) starts at the active bin, read
    with the rest of the quote: a quote-only range's top bin is the active one
    (a deposit with no X in the active bin puts its Y there:
    ``favor_x_in_active_id`` is false), a base-only range's bottom bin the one
    above it (the active bin takes no X from such a deposit). Every other
    range is its prices' bins, refused on a side it does not take."""
    price = bin_price(active_id, bin_step, dx, dy)
    if intent.by_index:
        lower, upper = intent.lower_index, intent.upper_index
        assert lower is not None and upper is not None
        check_on_grid("lower_index", lower, 1, MAX_BIN_ID)
        check_on_grid("upper_index", upper, 1, MAX_BIN_ID)
        check_sides(
            price,
            bin_price(lower, bin_step, dx, dy),
            bin_price(upper, bin_step, dx, dy),
            intent.baseTokenAmount,
            intent.quoteTokenAmount,
        )
        return lower, upper
    if intent.from_price == "upperPrice":
        assert intent.lowerPrice is not None
        lower = bin_id_from_price(intent.lowerPrice, dx, dy, bin_step, True)
        if lower > active_id:
            raise DlmmError(
                f"lowerPrice {intent.lowerPrice} is above the price {price:.6g}: "
                "a quote-only range runs from the price down to it"
            )
        return lower, active_id
    if intent.from_price == "lowerPrice":
        assert intent.upperPrice is not None
        upper = bin_id_from_price(intent.upperPrice, dx, dy, bin_step, False)
        if upper <= active_id:
            raise DlmmError(
                f"upperPrice {intent.upperPrice} is not above the price "
                f"{price:.6g}: a base-only range runs from the price up to it"
            )
        return active_id + 1, upper
    assert intent.lowerPrice is not None and intent.upperPrice is not None
    check_sides(
        price,
        intent.lowerPrice,
        intent.upperPrice,
        intent.baseTokenAmount,
        intent.quoteTokenAmount,
    )
    return (
        bin_id_from_price(intent.lowerPrice, dx, dy, bin_step, True),
        bin_id_from_price(intent.upperPrice, dx, dy, bin_step, False),
    )


def _steps(
    raw_steps,
    signers: list[Keypair],
    label: str,
    each_signs: bool = False,
) -> list[Step]:
    """The native build's steps. ``signers`` sign the first, or with
    ``each_signs`` one each, in order (a position per step)."""
    steps = []
    count = len(raw_steps)
    if each_signs and len(signers) != count:
        raise DlmmError(f"{count} transactions, but {len(signers)} new positions")
    for i, (ixs, units, _deposit) in enumerate(raw_steps):
        if each_signs:
            mine = [signers[i]]
        else:
            mine = signers if i == 0 else []
        steps.append(
            Step(
                instructions=[to_solders(ix) for ix in ixs],
                signers=mine,
                label=label if count == 1 else f"{label} {i + 1}/{count}",
                compute_units=units,
            )
        )
    return steps


# An open over 70 bins as a position per bin array (``position_count``,
# ``transactions_for`` and the native ``chunk_by_bin_array``) is unused while
# :data:`MAX_OPEN_BINS` is 70: each open is one position. INV-59 can use it.


def position_count(min_bin_id: int, max_bin_id: int, chunked: bool) -> int:
    """How many positions an open of ``[min_bin_id, max_bin_id]`` makes: one
    when ``chunked``, else one per transaction (:func:`transactions_for`)."""
    return 1 if chunked else transactions_for(min_bin_id, max_bin_id)


def transactions_for(min_bin_id: int, max_bin_id: int) -> int:
    """The transactions an open of ``[min_bin_id, max_bin_id]`` takes: one up
    to :data:`BINS_PER_TRANSACTION` bins, else one per bin array it covers
    (the native ``chunk_by_bin_array``): ⌈bins / 70⌉, or one more as the
    range falls on the arrays."""
    if max_bin_id - min_bin_id + 1 <= BINS_PER_TRANSACTION:
        return 1
    return max_bin_id // BINS_PER_ARRAY - min_bin_id // BINS_PER_ARRAY + 1


class MeteoraDlmm:
    """The Meteora DLMM adapter."""

    name: ClassVar[str] = NAME
    #: A position spans a price range, and a deposit spreads by a strategy.
    takes_range: ClassVar[bool] = True
    takes_strategy: ClassVar[bool] = True
    program_ids: ClassVar[Mapping[str, str]]
    discriminators: ClassVar[Mapping[str, Mapping[bytes, str]]]

    async def requote(self, intent: Intent, ctx: Context, quote: Quote) -> Optional[Quote]:
        """``quote`` in smaller transactions, for a build whose transaction
        came out too large; ``None`` when it cannot be cut further."""
        return _smaller(intent, quote)

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, Liquidity):
            return await self._quote_lp(intent, ctx)
        raise DlmmError(
            f"{NAME} builds swaps and LP actions, not a {type(intent).__name__}"
        )

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        if quote.adapter != NAME:
            raise DlmmError(f"a quote from {quote.adapter} cannot be built by {NAME}")
        d = quote.details
        if isinstance(intent, Swap):
            ixs = native.meteora_dlmm_swap(
                d["pool"],
                d["accounts"],
                intent.owner,
                d["swap_for_y"],
                d["exact_out"],
                d["amount"],
                d["threshold"],
                d["bin_arrays"],
            )
            return Built(steps=_steps([(ixs, None, None)], [], "swap"))
        if not isinstance(intent, Liquidity):
            raise DlmmError(f"{NAME} cannot build a {type(intent).__name__}")
        action = intent.action
        if action == "open":
            check_width(d["min_bin_id"], d["max_bin_id"], d["bin_step"])
            chunked = d.get("chunked", False)
            count = position_count(d["min_bin_id"], d["max_bin_id"], chunked)
            positions = [_new_position() for _ in range(count)]
            raw_steps = native.meteora_dlmm_open(
                d["pool"],
                d["accounts"],
                intent.owner,
                [str(p.pubkey()) for p in positions],
                d["min_bin_id"],
                d["max_bin_id"],
                d["amount_x"],
                d["amount_y"],
                d["strategy"],
                d["slippage_bps"],
                chunked,
            )
            return Built(
                steps=_steps(
                    raw_steps,
                    positions,
                    "open position",
                    each_signs=count > 1,
                ),
                # The new position(s), for the signer's answer once it lands.
                created={"position": ", ".join(str(p.pubkey()) for p in positions)},
            )
        if action == "add":
            raw_steps = native.meteora_dlmm_add(
                d["position"],
                d["accounts"],
                intent.owner,
                d["amount_x"],
                d["amount_y"],
                d["strategy"],
                d["slippage_bps"],
                d["bins_per_transaction"],
            )
            return Built(steps=_steps(raw_steps, [], "add liquidity"))
        if action == "remove":
            raw_steps = native.meteora_dlmm_remove(
                d["position"],
                d["accounts"],
                intent.owner,
                d["bps"],
                d["bins_per_transaction"],
            )
            return Built(steps=_steps(raw_steps, [], "remove liquidity"))
        if action == "collect":
            raw_steps = native.meteora_dlmm_collect(
                d["position"], d["accounts"], intent.owner, d["bins_per_transaction"]
            )
            return Built(steps=_steps(raw_steps, [], "collect fees"))
        raw_steps = native.meteora_dlmm_close(
            d["position"], d["accounts"], intent.owner, d["bins_per_transaction"]
        )
        steps = _steps(raw_steps, [], "close position")
        if len(steps) > 1:
            # Its own last transaction (the native build's): it closes only
            # once the ones before it emptied the position.
            steps[-1] = dataclasses.replace(
                steps[-1], after_previous=True, compute_units=CLOSE_COMPUTE_UNITS
            )
        return Built(steps=steps)

    # --- swaps ---------------------------------------------------------------

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise DlmmError(
                "a Meteora DLMM swap names its poolAddress: the module does not look pools up"
            )
        snapshot = Snapshot()
        info = await _read_pool(ctx.rpc, snapshot, intent.poolAddress, intent.owner)
        x, y = info["token_x_mint"], info["token_y_mint"]
        if {intent.tokenIn, intent.tokenOut} != {x, y}:
            raise DlmmError(
                f"pool {intent.poolAddress} trades {x} and {y}, not {intent.tokenIn} for {intent.tokenOut}"
            )
        swap_for_y = intent.tokenIn == x
        arrays = native.meteora_dlmm_swap_bin_arrays(
            intent.poolAddress, snapshot.tuples(), swap_for_y, SWAP_BIN_ARRAYS
        )
        await snapshot.read(ctx.rpc, arrays)
        amount_mint = intent.tokenOut if not intent.exactIn else intent.tokenIn
        amount = raw(intent.amount, _decimals(snapshot, amount_mint))
        if amount <= 0:
            raise DlmmError(
                f"{intent.amount} is less than one raw unit of {amount_mint}"
            )
        gross = amount
        amount_in, amount_out, threshold, fee, protocol_fee, crossed, start, end = (
            native.meteora_dlmm_quote(
                intent.poolAddress,
                snapshot.tuples(),
                swap_for_y,
                not intent.exactIn,
                amount,
                in_bps(intent.slippagePct),
                _now(),
                snapshot.epoch(),
            )
        )
        details: dict[str, Any] = {
            "pool": intent.poolAddress,
            "accounts": snapshot.tuples(),
            "swap_for_y": swap_for_y,
            "exact_out": not intent.exactIn,
            "amount": amount,
            "threshold": threshold,
            # An exact-out swap's: the most its slippage lets it spend.
            **({} if intent.exactIn else {"max_in": threshold}),
            "bin_arrays": crossed,
            "fee": fee,
            "protocol_fee": protocol_fee,
            "start_bin_id": start,
            "end_bin_id": end,
        }
        return Quote(
            adapter=NAME,
            details=details,
            in_amount=gross if intent.exactIn else amount_in,
            out_amount=amount_out,
            min_out=amount_out if not intent.exactIn else threshold,
        )

    # --- liquidity -----------------------------------------------------------

    async def _quote_lp(self, intent: Liquidity, ctx: Context) -> Quote:
        if intent.adapter != NAME:
            raise DlmmError(f"an LP intent on {intent.adapter} is not {NAME}'s")
        if intent.action == "open":
            return await self._quote_open(intent, ctx)
        return await self._quote_position(intent, ctx)

    async def _quote_open(self, intent: Liquidity, ctx: Context) -> Quote:
        assert intent.poolAddress and intent.has_range
        snapshot = Snapshot()
        info = await _read_pool(ctx.rpc, snapshot, intent.poolAddress, intent.owner)
        x, y = info["token_x_mint"], info["token_y_mint"]
        dx, dy = _decimals(snapshot, x), _decimals(snapshot, y)
        base, quote_amount = intent.baseTokenAmount, intent.quoteTokenAmount
        lower, upper = open_bins(intent, info["active_id"], info["bin_step"], dx, dy)
        check_width(lower, upper, info["bin_step"])
        await snapshot.read(
            ctx.rpc, native.meteora_dlmm_bin_arrays(intent.poolAddress, lower, upper)
        )
        details = {
            "pool": intent.poolAddress,
            "accounts": snapshot.tuples(),
            "min_bin_id": lower,
            "max_bin_id": upper,
            "bin_step": info["bin_step"],
            #: The price the range was read against: the active bin's.
            "price": str(_active_price(info, dx, dy)),
            "mint_x": x,
            "mint_y": y,
            "strategy": _strategy(intent),
            "slippage_bps": slippage_bps_of(intent),
        }
        amounts = {x: raw(base or Decimal(0), dx), y: raw(quote_amount or Decimal(0), dy)}
        details |= {"amount_x": amounts[x], "amount_y": amounts[y]}
        return Quote(
            adapter=NAME,
            details=details,
            deposits={x: details["amount_x"], y: details["amount_y"]},
        )

    async def _quote_position(self, intent: Liquidity, ctx: Context) -> Quote:
        assert intent.positionAddress
        snapshot = Snapshot()
        await snapshot.read(ctx.rpc, [intent.positionAddress, CLOCK])
        account = snapshot.get(intent.positionAddress)
        if account is None:
            raise DlmmError(
                f"position {intent.positionAddress} does not exist (closed?)"
            )
        if account.owner != PROGRAM:
            raise DlmmError(f"{intent.positionAddress} is not a Meteora DLMM position")
        pool, owner, lower, upper = native.meteora_dlmm_position_range(
            intent.positionAddress, account.owner, account.data
        )
        if owner != intent.owner:
            raise DlmmError(
                f"position {intent.positionAddress} belongs to {owner}, not {intent.owner}"
            )
        await snapshot.read(ctx.rpc, native.meteora_dlmm_bin_arrays(pool, lower, upper))
        info = await _read_pool(ctx.rpc, snapshot, pool, intent.owner)
        details: dict[str, Any] = {
            "pool": pool,
            "position": intent.positionAddress,
            "accounts": snapshot.tuples(),
            "bins_per_transaction": BINS_PER_ACTION[intent.action],
        }
        if intent.action == "close" and not _holds_liquidity(
            intent.positionAddress, snapshot
        ):
            # Only fees left (a 100% remove landed): the native close claims
            # them as a collect does, so it is cut at a claim's width.
            details["bins_per_transaction"] = CLAIM_BINS_PER_TRANSACTION
        if intent.action == "add":
            dx = _decimals(snapshot, info["token_x_mint"])
            dy = _decimals(snapshot, info["token_y_mint"])
            x, y = info["token_x_mint"], info["token_y_mint"]
            amounts = {
                x: raw(intent.baseTokenAmount or Decimal(0), dx),
                y: raw(intent.quoteTokenAmount or Decimal(0), dy),
            }
            details |= {
                "mint_x": x,
                "mint_y": y,
                "amount_x": amounts[x],
                "amount_y": amounts[y],
                "strategy": _strategy(intent),
                "slippage_bps": slippage_bps_of(intent),
            }
        deposits = {}
        if intent.action == "add":
            deposits = {
                info["token_x_mint"]: details["amount_x"],
                info["token_y_mint"]: details["amount_y"],
            }
        if intent.action == "remove":
            assert intent.percentageToRemove is not None
            details["bps"] = int(intent.percentageToRemove * 100)
        return Quote(adapter=NAME, details=details, deposits=deposits)


def _holds_liquidity(position: str, snapshot: Snapshot) -> bool:
    """Whether ``position`` holds liquidity in any bin (the native close's
    ``bin_range_with_shares``): its close then removes it, else it only
    claims."""
    *_, bins = native.meteora_dlmm_position(position, snapshot.tuples())
    return any(shares for *_, shares in bins)


def _smaller(intent: Intent, quote: Quote) -> Optional[Quote]:
    """``quote`` built in smaller transactions, or None when it cannot be: an
    open that does not fit (bin arrays to create, transfer-hook accounts) as
    one position created on its own and funded after; an add, remove, collect
    or close with 70 bins fewer in each transaction, down to 70."""
    if not isinstance(intent, Liquidity):
        return None
    d = quote.details
    if intent.action == "open":
        if d.get("chunked"):
            return None
        return dataclasses.replace(quote, details={**d, "chunked": True})
    bins = d["bins_per_transaction"]
    if bins <= BINS_PER_TRANSACTION:
        return None
    fewer = max(BINS_PER_TRANSACTION, bins - BINS_PER_TRANSACTION)
    return dataclasses.replace(quote, details={**d, "bins_per_transaction": fewer})


# --- reads -------------------------------------------------------------------

#: Anchor's discriminator of a PositionV2 account.
POSITION_DISCRIMINATOR = hashlib.sha256(b"account:PositionV2").digest()[:8]
#: A PositionV2 account's size in bytes (its layout, discriminator included):
#: the rent its close returns is the chain's rent-exempt minimum of it.
POSITION_BYTES = 8120


async def _position_rows(rpc, addresses: list[str]) -> list[dict[str, Any]]:
    """Each position, read and valued in the ``PositionInfo`` shape:
    token amounts, unclaimed fees, the range and the pool's price."""
    snapshot = Snapshot()
    await snapshot.read(rpc, [*addresses, CLOCK])
    ranges = {}
    for address in addresses:
        account = snapshot.get(address)
        if account is None:
            raise DlmmError(f"position {address} does not exist (closed?)")
        if account.owner != PROGRAM:
            raise DlmmError(f"{address} is not a Meteora DLMM position")
        ranges[address] = native.meteora_dlmm_position_range(
            address, account.owner, account.data
        )
    pools = sorted({r[0] for r in ranges.values()})
    arrays = [
        key
        for pool, _, lower, upper in ranges.values()
        for key in native.meteora_dlmm_bin_arrays(pool, lower, upper)
    ]
    await snapshot.read(rpc, [*pools, *arrays])
    infos = {}
    for pool in pools:
        account = snapshot.get(pool)
        if account is None:
            raise DlmmError(f"pool {pool} does not exist")
        infos[pool] = native.meteora_dlmm_pool(pool, account.owner, account.data)
    await snapshot.read(
        rpc,
        [m for i in infos.values() for m in (i["token_x_mint"], i["token_y_mint"])],
    )
    rows = []
    for address in addresses:
        pool = ranges[address][0]
        info = infos[pool]
        x, y = info["token_x_mint"], info["token_y_mint"]
        dx, dy = _decimals(snapshot, x), _decimals(snapshot, y)
        lower, upper, _, amount_x, amount_y, fee_x, fee_y, _, _ = (
            native.meteora_dlmm_position(address, snapshot.tuples())
        )
        step = info["bin_step"]
        rows.append(
            {
                "address": address,
                "poolAddress": pool,
                "baseTokenAddress": x,
                "quoteTokenAddress": y,
                "baseTokenAmount": float(Decimal(amount_x).scaleb(-dx)),
                "quoteTokenAmount": float(Decimal(amount_y).scaleb(-dy)),
                "baseFeeAmount": float(Decimal(fee_x).scaleb(-dx)),
                "quoteFeeAmount": float(Decimal(fee_y).scaleb(-dy)),
                "lowerBinId": lower,
                "upperBinId": upper,
                "lowerPrice": _range_price(lower, step, dx, dy),
                "upperPrice": _range_price(upper, step, dx, dy),
                "price": float(_active_price(info, dx, dy)),
            }
        )
    return rows


async def position(rpc, address: str) -> dict[str, Any]:
    """One DLMM position, as :func:`positions` shows each."""
    return (await _position_rows(rpc, [address]))[0]


async def positions(rpc, wallet: str) -> list[dict[str, Any]]:
    """``wallet``'s DLMM positions, read from the chain."""
    found = await rpc.call(
        "getProgramAccounts",
        [
            PROGRAM,
            {
                "encoding": "base64",
                "commitment": "confirmed",
                "dataSlice": {"offset": 0, "length": 0},
                "filters": [
                    {
                        "memcmp": {
                            "offset": 0,
                            "bytes": base64.b64encode(POSITION_DISCRIMINATOR).decode(),
                            "encoding": "base64",
                        }
                    },
                    {"memcmp": {"offset": 40, "bytes": wallet}},
                ],
            },
        ],
    )
    addresses = sorted(item["pubkey"] for item in found)
    return await _position_rows(rpc, addresses) if addresses else []


def _declare() -> None:
    program, named = native.meteora_dlmm_declaration()
    MeteoraDlmm.program_ids = {program: "Meteora DLMM"}
    MeteoraDlmm.discriminators = {program: {bytes(d): n for d, n in named}}


_declare()
ADAPTER = REGISTRY.register(MeteoraDlmm())
