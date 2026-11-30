"""Orca Whirlpools (``orca``): swaps in a named whirlpool, and positions —
open (the position NFT under Token-2022 with its metadata, as Orca's SDK opens
them), add, remove, collect (fees and rewards) and close.

Python reads accounts; Rust (``condor_tx_py.orca_*``, the ``native/venues/orca``
crate on Orca's ``orca_whirlpools_client`` and ``orca_whirlpools_core``, used
with Orca's permission: ``NOTICE``) turns their bytes into quotes and
instructions. A Rust call reads in stages (a position names its whirlpool, a
whirlpool its mints and tick arrays): it answers either the addresses it still
needs or its result, and :class:`_Reader` reads them and calls again until it
is done.

A deposit is quoted first and built from the quote: the build takes at most
the quoted amounts, and the slippage bounds the price around the quoted one.
A withdrawal is built with the minimums its quote computed. Native SOL goes
through the owner's wrapped-SOL associated account, created, funded and closed
around the operation when it did not exist.

A position is named by its NFT's mint, as Orca's SDK and Raydium CLMM name
theirs. A whirlpool's ``base`` is its token A and ``quote`` its token B;
prices are token B per token A.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Any, Callable, Optional

import condor_tx_py as native
from condor_tx_py import NativeError
from solders.keypair import Keypair

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.connectors.raydium_utils import RAYDIUM_LOOKUP_TABLE
from hummingbot.connector.gateway.solana.intents import (
    Intent,
    IntentError,
    Liquidity,
    NothingToClaim,
    Swap,
    check_on_grid,
    in_bps,
    raw_units,
    share_of,
    slippage_bps_of,
)
from hummingbot.connector.gateway.solana.ix import to_solders
from hummingbot.connector.gateway.solana.rpc import Rpc

NAME = "orca_clmm"
PROGRAM_NAME = "Orca Whirlpools"
PROGRAM_ID, _INSTRUCTIONS = native.orca_program()
#: The last tick index each side of 0 (Whirlpool's ``MAX_TICK_INDEX``).
MAX_TICK = 443636
WSOL_MINT = "So11111111111111111111111111111111111111112"
TOKEN_PROGRAMS = (
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
)

#: The lookup table every Orca build compiles against. Orca keeps none of its
#: own; Raydium's shared table holds the sysvars and mints an Orca build names
#: as plain accounts (Rent, wrapped SOL, the token and system programs passed
#: as accounts), about 30 bytes off an open, whose 1,232 are tight. A program
#: an instruction calls stays in the message itself.
LOOKUP_TABLE = RAYDIUM_LOOKUP_TABLE

#: A read is at most this many stages (the deepest, a close, reads four).
MAX_STAGES = 8

#: Accounts as Rust takes them: address → ``(owner, data)``, ``None`` if absent.
Accounts = dict[str, Optional[tuple[str, bytes]]]


@dataclass
class _Reader:
    """The accounts one quote or build has read, shared by its Rust calls."""

    rpc: Rpc
    accounts: Accounts = field(default_factory=dict)
    _epoch: Optional[int] = None

    async def epoch(self) -> int:
        if self._epoch is None:
            self._epoch = await accounts.epoch(self.rpc)
        return self._epoch

    async def read(self, keys: list[str]) -> None:
        _, found = await accounts.read(self.rpc, keys)
        self.accounts.update(
            {k: None if a is None else (a.owner, a.data) for k, a in found.items()}
        )

    async def complete(self, fn: Callable[..., tuple], *args: Any) -> Any:
        """``fn(accounts, *args)`` once it needs nothing more: its answer. A
        refusal from Rust is the caller's to change (:class:`IntentError`)."""
        for _ in range(MAX_STAGES):
            try:
                needs, answer = fn(self.accounts, *args)
            except NativeError as e:
                raise IntentError(f"Orca: {e}") from None
            if not needs:
                return answer
            await self.read(needs)
        raise IntentError(
            f"{fn.__name__} still needs accounts after {MAX_STAGES} reads"
        )

    async def owned(self, address: str, what: str) -> None:
        """Refuse ``address`` unless it is an account of the Whirlpool program."""
        if address not in self.accounts:
            await self.read([address])
        account = self.accounts[address]
        if account is None:
            raise IntentError(f"Orca {what} {address} does not exist")
        if account[0] != PROGRAM_ID:
            raise IntentError(f"{address} is not an Orca {what} (owner {account[0]})")

    async def pool(self, whirlpool: str) -> dict[str, Any]:
        await self.owned(whirlpool, "whirlpool")
        return await self.complete(native.orca_pool, whirlpool, await self.epoch())

    async def position(self, position_mint: str) -> dict[str, Any]:
        address = position_address(position_mint)
        await self.owned(address, f"position of NFT {position_mint}")
        return await self.complete(native.orca_position, address, await self.epoch())


def position_address(position_mint: str) -> str:
    """The position account of the position NFT ``position_mint``."""
    try:
        return native.orca_position_address(position_mint)
    except NativeError as e:
        raise IntentError(str(e)) from None


def _now() -> int:
    return int(time.time())


def _raw(amount: Optional[Decimal], decimals: int, what: str) -> int:
    return 0 if amount is None else raw_units(amount, decimals, what)


# ── prices and ticks ─────────────────────────────────────────────────────────


def sqrt_price_x64(price: Decimal, decimals_a: int, decimals_b: int) -> int:
    """A price of token A in token B (token units) as a Q64.64 sqrt price of
    raw units, rounded down."""
    with localcontext() as c:
        c.prec = 60
        scaled = price * Decimal(10) ** (decimals_b - decimals_a)
        return int(
            (scaled.sqrt() * Decimal(2) ** 64).to_integral_value(rounding=ROUND_FLOOR)
        )


def price_of_sqrt(sqrt: int, decimals_a: int, decimals_b: int) -> Decimal:
    """A Q64.64 sqrt price of raw units as token A's price in token B."""
    with localcontext() as c:
        c.prec = 60
        root = Decimal(sqrt) / Decimal(2) ** 64
        return root * root * Decimal(10) ** (decimals_a - decimals_b)


def price_at_tick(tick: int, decimals_a: int, decimals_b: int) -> Decimal:
    return price_of_sqrt(native.orca_sqrt_price_at_tick(tick), decimals_a, decimals_b)


def pool_price(info: dict[str, Any]) -> Decimal:
    """The whirlpool's price now, token A in token B, from its sqrt price."""
    return price_of_sqrt(info["sqrt_price"], info["decimals_a"], info["decimals_b"])


def tick_for_price(price: Decimal, info: dict[str, Any], round_up: bool) -> int:
    """The initializable tick on the whirlpool's spacing for ``price`` (token
    A in token B, token units): rounded up for an upper edge, down for a
    lower one, as Orca's SDK rounds them."""
    return native.orca_tick_for_sqrt_price(
        sqrt_price_x64(price, info["decimals_a"], info["decimals_b"]),
        info["tick_spacing"],
        round_up,
    )


def open_ticks(intent: Liquidity, info: dict[str, Any]) -> tuple[int, int]:
    """An open's lower and upper tick, on the pool's spacing: the lower
    rounded down and the upper up, as Orca's SDK rounds them. A one-sided
    range that left out its inner edge (:attr:`Liquidity.from_price`) starts at
    the price as the pool's state reads it: a quote-only range's upper tick is
    the last initializable one at or below the current tick, a base-only
    range's lower tick the first above it (the program takes only token B
    when the current tick is at or past the upper, only token A when it is
    below the lower)."""
    spacing, current = info["tick_spacing"], info["tick_current"]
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

    def tick(price: Optional[Decimal], round_up: bool) -> int:
        assert price is not None
        return tick_for_price(price, info, round_up)

    if intent.from_price == "upperPrice":
        lower, upper = tick(intent.lowerPrice, False), at
        if lower >= upper:
            raise IntentError(
                f"lowerPrice {intent.lowerPrice} is not below the price "
                f"{pool_price(info):.6g} by a tick: a quote-only range runs from "
                "the price down to it"
            )
        return lower, upper
    if intent.from_price == "lowerPrice":
        lower, upper = at + spacing, tick(intent.upperPrice, True)
        if lower >= upper:
            raise IntentError(
                f"upperPrice {intent.upperPrice} is not above the price "
                f"{pool_price(info):.6g} by a tick: a base-only range runs from "
                "the price up to it"
            )
        return lower, upper
    lower, upper = tick(intent.lowerPrice, False), tick(intent.upperPrice, True)
    if lower >= upper:
        raise IntentError(
            f"{intent.lowerPrice}-{intent.upperPrice} rounds to one tick ({lower}) "
            f"at spacing {spacing}: widen the range"
        )
    return lower, upper


# ── the adapter ──────────────────────────────────────────────────────────────


def _deposits(d: dict[str, Any]) -> dict[str, int]:
    """What a deposit quote takes from the owner, per mint."""
    return {d["mint_a"]: d["token_max_a"], d["mint_b"]: d["token_max_b"]}


def _owes(q: dict[str, Any]) -> bool:
    """Whether a harvest quote collects anything: fees or a reward."""
    return any(v > 0 for k, v in q.items() if k.startswith(("fee_owed", "reward_owed")))


class Orca:
    name = NAME
    program_ids = {PROGRAM_ID: PROGRAM_NAME}
    discriminators = {PROGRAM_ID: {bytes(disc): ix for ix, disc in _INSTRUCTIONS}}
    takes_range = True

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, Liquidity):
            if intent.action == "open":
                return await self._quote_open(intent, ctx)
            if intent.action == "add":
                return await self._quote_add(intent, ctx)
            return await self._quote_withdraw(intent, ctx)
        raise IntentError(f"Orca does not build a {type(intent).__name__}")

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        d = quote.details
        r = _Reader(ctx.rpc)
        epoch = await r.epoch()
        signers: list[Keypair] = []
        created: dict[str, str] = {}
        if d["action"] == "swap":
            _, ixs = await r.complete(
                native.orca_swap,
                d["whirlpool"],
                intent.owner,
                d["mint"],
                d["amount"],
                d["exact_in"],
                d["slippage_bps"],
                epoch,
                _now(),
            )
        elif d["action"] == "open":
            nft = Keypair()
            signers.append(nft)
            _, ixs = await r.complete(
                native.orca_open,
                d["whirlpool"],
                intent.owner,
                str(nft.pubkey()),
                d["tick_lower"],
                d["tick_upper"],
                d["token_max_a"],
                d["token_max_b"],
                d["sqrt_price"],
                d["slippage_bps"],
                epoch,
            )
            created["position"] = str(nft.pubkey())
        elif d["action"] == "add":
            _, ixs = await r.complete(
                native.orca_add,
                d["position"],
                intent.owner,
                d["token_max_a"],
                d["token_max_b"],
                d["sqrt_price"],
                d["slippage_bps"],
                epoch,
            )
        elif d["action"] == "remove":
            _, ixs = await r.complete(
                native.orca_remove,
                d["position"],
                intent.owner,
                d["liquidity"],
                d["slippage_bps"],
                (d["token_min_a"], d["token_min_b"]),
                epoch,
            )
        elif d["action"] == "collect":
            _, ixs = await r.complete(
                native.orca_harvest, d["position"], intent.owner, epoch, _now()
            )
        elif d["action"] == "close":
            _, ixs = await r.complete(
                native.orca_close,
                d["position"],
                intent.owner,
                d["slippage_bps"],
                (d["token_min_a"], d["token_min_b"]),
                epoch,
                _now(),
            )
        else:
            raise IntentError(f"unknown Orca quote action {d['action']!r}")
        step = Step(
            instructions=[to_solders(ix) for ix in ixs],
            lookup_tables=[LOOKUP_TABLE],
            signers=signers,
        )
        return Built(steps=[step], created=created)

    # ── swap ────────────────────────────────────────────────────────────────

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise IntentError("an Orca swap names its whirlpool (pool)")
        r = _Reader(ctx.rpc)
        info = await r.pool(intent.poolAddress)
        decimals = {
            info["mint_a"]: info["decimals_a"],
            info["mint_b"]: info["decimals_b"],
        }
        if {intent.tokenIn, intent.tokenOut} != set(decimals):
            raise IntentError(
                f"whirlpool {intent.poolAddress} trades {info['mint_a']} and "
                f"{info['mint_b']}, not {intent.tokenIn} for {intent.tokenOut}"
            )
        mint = intent.tokenOut if not intent.exactIn else intent.tokenIn
        amount = raw_units(intent.amount, decimals[mint], "amount")
        if amount <= 0:
            raise IntentError(f"amount {intent.amount} is zero in raw units of {mint}")
        exact_in = intent.exactIn
        gross = amount
        q, _ = await r.complete(
            native.orca_swap,
            intent.poolAddress,
            intent.owner,
            mint,
            amount,
            exact_in,
            in_bps(intent.slippagePct),
            await r.epoch(),
            _now(),
        )
        if exact_in:
            amounts = {
                "in_amount": gross,
                "out_amount": q["token_est_out"],
                "min_out": q["token_min_out"],
            }
        else:
            amounts = {
                "in_amount": q["token_est_in"],
                "out_amount": q["token_out"],
                "min_out": q["token_out"],
            }
        return Quote(
            adapter=self.name,
            details={
                "action": "swap",
                "whirlpool": intent.poolAddress,
                "input_mint": intent.tokenIn,
                "output_mint": intent.tokenOut,
                "mint": mint,
                "amount": amount,
                "exact_in": exact_in,
                "slippage_bps": in_bps(intent.slippagePct),
                "trade_fee": q["trade_fee"],
                # An exact-out swap's: the most its slippage lets it spend.
                **({} if exact_in else {"max_in": q["token_max_in"]}),
            },
            **amounts,
        )

    # ── deposits ────────────────────────────────────────────────────────────

    async def _deposit(
        self,
        ctx: Context,
        r: _Reader,
        intent: Liquidity,
        whirlpool: str,
        lower: int,
        upper: int,
    ) -> dict[str, Any]:
        if slippage_bps_of(intent) is None:
            raise IntentError(f"an Orca {intent.action} names its slippagePct")
        info = await r.pool(whirlpool)
        a, b = info["mint_a"], info["mint_b"]
        most = {
            a: _raw(intent.baseTokenAmount, info["decimals_a"], "baseTokenAmount"),
            b: _raw(
                intent.quoteTokenAmount, info["decimals_b"], "quoteTokenAmount"
            ),
        }
        quoted = await r.complete(
            native.orca_deposit,
            whirlpool,
            lower,
            upper,
            most[a],
            most[b],
            slippage_bps_of(intent),
            await r.epoch(),
        )
        return {
            **quoted,
            "whirlpool": whirlpool,
            "slippage_bps": slippage_bps_of(intent),
        }

    async def _quote_open(self, intent: Liquidity, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise IntentError("an Orca open names its whirlpool (pool)")
        r = _Reader(ctx.rpc)
        info = await r.pool(intent.poolAddress)
        lower, upper = open_ticks(intent, info)
        d = await self._deposit(ctx, r, intent, intent.poolAddress, lower, upper)
        da, db = d["decimals_a"], d["decimals_b"]
        return Quote(
            adapter=self.name,
            details={
                "action": "open",
                #: The price the range was read against.
                "price": str(price_of_sqrt(d["sqrt_price"], da, db)),
                "lower_price": str(price_at_tick(lower, da, db)),
                "upper_price": str(price_at_tick(upper, da, db)),
                **d,
            },
            deposits=_deposits(d),
        )

    async def _held(self, r: _Reader, owner: str, position_mint: str) -> dict:
        """The position of the NFT ``position_mint``, refused unless ``owner``
        holds the NFT."""
        p = await r.position(position_mint)
        if position_mint not in r.accounts:
            await r.read([position_mint])
        nft = r.accounts[position_mint]
        if nft is None or nft[0] not in TOKEN_PROGRAMS:
            raise IntentError(f"{position_mint} is not an Orca position NFT")
        holding = native.ata_address(owner, position_mint, nft[0])
        await r.read([holding])
        account = r.accounts[holding]
        if account is None or native.read_token_account(nft[0], account[1])[2] != 1:
            raise IntentError(f"{owner} does not hold Orca position {position_mint}")
        return p

    async def _quote_add(self, intent: Liquidity, ctx: Context) -> Quote:
        r = _Reader(ctx.rpc)
        p = await self._held(r, intent.owner, intent.positionAddress)
        d = await self._deposit(
            ctx, r, intent, p["whirlpool"], p["tick_lower"], p["tick_upper"]
        )
        return Quote(
            adapter=self.name,
            details={
                "action": "add",
                "position_mint": intent.positionAddress,
                "position": position_address(intent.positionAddress),
                **d,
            },
            deposits=_deposits(d),
        )

    # ── withdrawals ─────────────────────────────────────────────────────────

    async def _quote_withdraw(self, intent: Liquidity, ctx: Context) -> Quote:
        r = _Reader(ctx.rpc)
        p = await self._held(r, intent.owner, intent.positionAddress)
        address = position_address(intent.positionAddress)
        held = p["liquidity"]
        epoch = await r.epoch()
        details: dict[str, Any] = {
            "action": intent.action,
            "position_mint": intent.positionAddress,
            "position": address,
        }
        if intent.action == "collect":
            q, _ = await r.complete(
                native.orca_harvest, address, intent.owner, epoch, _now()
            )
            if not _owes(q):
                raise NothingToClaim(
                    f"Orca position {intent.positionAddress} has no fees or rewards to claim"
                )
            return Quote(adapter=self.name, details={**details, **q})
        if held and slippage_bps_of(intent) is None:
            raise IntentError(f"an Orca {intent.action} names its slippagePct")
        slippage = slippage_bps_of(intent) or 0
        if intent.action == "remove":
            liquidity = share_of(held, intent.percentageToRemove)
            if liquidity <= 0:
                raise IntentError(
                    f"{intent.percentageToRemove}% of position {intent.positionAddress}'s "
                    f"liquidity ({held}) is nothing"
                )
            q, _ = await r.complete(
                native.orca_remove,
                address,
                intent.owner,
                liquidity,
                slippage,
                None,
                epoch,
            )
        else:
            q, _ = await r.complete(
                native.orca_close, address, intent.owner, slippage, None, epoch, _now()
            )
        return Quote(
            adapter=self.name,
            details={**details, **q, "slippage_bps": slippage},
        )


REGISTRY.register(Orca())


# ── pools ────────────────────────────────────────────────────────────────────


def pool_info(info: dict[str, Any], whirlpool: str) -> dict[str, Any]:
    """A whirlpool as Gateway's ``ClmmPoolInfo`` names it, but its fee and
    vault holdings (``orca_clmm_pools.pool_info`` adds them): its mints, the
    price of token A in token B and the active tick (``activeBinId``)."""
    return {
        "address": whirlpool,
        "baseTokenAddress": info["mint_a"],
        "quoteTokenAddress": info["mint_b"],
        "price": pool_price(info),
        "activeBinId": info["tick_current"],
    }


async def read_pool(rpc: Rpc, whirlpool: str) -> dict[str, Any]:
    """``whirlpool``'s mints, decimals, spacing, tick and price, read now."""
    return await _Reader(rpc).pool(whirlpool)


#: The tick arrays read each side of a whirlpool's current one.
ARRAYS_EACH_SIDE = 4
#: The ticks one tick array holds.
TICK_ARRAY_SIZE = 88


async def liquidity(
    rpc: Rpc, whirlpool: str
) -> tuple[dict[str, Any], list[tuple[int, int, int, int]]]:
    """``whirlpool`` and its liquidity by tick range, across the tick arrays
    :data:`ARRAYS_EACH_SIDE` each side of the current one, lowest first:
    ``(tick_lower, tick_upper, amount_a, amount_b)``, raw."""
    r = _Reader(rpc)
    info = await r.pool(whirlpool)
    spacing = info["tick_spacing"]
    start = native.orca_tick_array_start(info["tick_current"], spacing)
    span = TICK_ARRAY_SIZE * spacing
    starts = [start + k * span for k in range(-ARRAYS_EACH_SIDE, ARRAYS_EACH_SIDE + 1)]
    ranges = await r.complete(native.orca_liquidity, whirlpool, starts)
    return info, ranges


# ── reads, in the position-info shape ────────────────────────────────────────


def _units(raw: int, decimals: int) -> float:
    return float(Decimal(raw).scaleb(-decimals))


def _row(position_mint: str, p: dict[str, Any]) -> dict[str, Any]:
    """``p`` (``orca_position``) as a ``position-info`` row, named by its NFT."""
    da, db = p["decimals_a"], p["decimals_b"]
    return {
        "address": position_mint,
        "poolAddress": p["whirlpool"],
        "baseTokenAddress": p["mint_a"],
        "quoteTokenAddress": p["mint_b"],
        "lowerPrice": float(price_at_tick(p["tick_lower"], da, db)),
        "upperPrice": float(price_at_tick(p["tick_upper"], da, db)),
        "price": p["price"],
        "baseTokenAmount": _units(p["amount_a"], da),
        "quoteTokenAmount": _units(p["amount_b"], db),
        "baseFeeAmount": _units(p["fee_owed_a"], da),
        "quoteFeeAmount": _units(p["fee_owed_b"], db),
        "lowerBinId": p["tick_lower"],
        "upperBinId": p["tick_upper"],
    }


async def position_info(rpc: Rpc, position_mint: str) -> dict[str, Any]:
    """One position, by its NFT's mint, as a ``position-info``: range and
    price in token units, amounts and uncollected fees."""
    return _row(position_mint, await _Reader(rpc).position(position_mint))


async def _held_nfts(rpc: Rpc, wallet: str) -> list[str]:
    """The mints ``wallet`` holds exactly one of, at zero decimals."""
    results = await asyncio.gather(
        *(
            rpc.call(
                "getTokenAccountsByOwner",
                [
                    wallet,
                    {"programId": program},
                    {"encoding": "jsonParsed", "commitment": "confirmed"},
                ],
            )
            for program in TOKEN_PROGRAMS
        )
    )
    mints = []
    for result in results:
        for row in result["value"]:
            info = row["account"]["data"]["parsed"]["info"]
            amount = info["tokenAmount"]
            if amount["decimals"] == 0 and amount["amount"] == "1":
                mints.append(info["mint"])
    return mints


async def positions_owned(rpc: Rpc, wallet: str) -> list[dict[str, Any]]:
    """``wallet``'s Orca positions, found from the position NFTs it holds
    (bundled positions aside), each as :func:`position_info` shows it."""
    mints = await _held_nfts(rpc, wallet)
    if not mints:
        return []
    addresses = {mint: position_address(mint) for mint in mints}
    r = _Reader(rpc)
    await r.read(list(addresses.values()))
    rows = []
    for mint, address in addresses.items():
        account = r.accounts[address]
        if account is None or account[0] != PROGRAM_ID:
            continue
        rows.append(_row(mint, await r.position(mint)))
    return rows
