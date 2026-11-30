"""Meteora DAMM v2 (``cp_amm``): swaps in a named pool, and positions — open,
add, remove, close and fee collection.

A DAMM v2 pool is one constant-product range from its minimum to its maximum
price, so a position has no range of its own: it is an NFT (Token-2022, held
by the owner) naming a share of the pool's liquidity. The pool's ``base`` is
its token A and ``quote`` its token B.

Pools, positions and their math are read and done in Rust (``meteora_amm``:
clients from the program's IDL, the quote and liquidity math ported from
Meteora's MIT damm-v2-sdk). Every build mirrors what the SDK builds — the
owner's token accounts created idempotently, SOL wrapped in and the
wrapped-SOL account closed after — so it decodes like the SDK's builds.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context as DecimalContext, Decimal
from typing import Any, Optional

import condor_tx_py as native
from solders.keypair import Keypair

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.accounts import TOKEN_2022_PROGRAM, Account
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.intents import (
    Intent,
    IntentError,
    Liquidity,
    Swap,
    in_bps,
    raw_units,
    slippage_bps_of,
)
from hummingbot.connector.gateway.solana.ix import to_solders
from hummingbot.connector.gateway.solana.rpc import Rpc

PROGRAM_ID = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG"
PROGRAM_NAME = "Meteora DAMM v2"
#: A pool's activation types: slot or unix time.
ACTIVATION_SLOT, ACTIVATION_TIMESTAMP = 0, 1
#: The size of a vesting account (8-byte discriminator, position, inner vesting, padding).
VESTING_SIZE = 184


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _raw(amount: Decimal, decimals: int, what: str) -> int:
    """``amount`` token units in raw units, as the SDK converts them
    (``Decimal(amount) × 10^decimals``, rounded half up); refused when it
    rounds to nothing."""
    raw = raw_units(amount, decimals, what, ROUND_HALF_UP)
    if raw <= 0:
        raise IntentError(f"{what} {amount} is less than one raw unit")
    return raw


def _units(raw: int, decimals: int) -> Decimal:
    return Decimal(raw) / (Decimal(10) ** decimals)


#: decimal.js's defaults, which the SDK's amounts are computed with: 20
#: significant digits, half away from zero.
_JS = DecimalContext(prec=20, rounding=ROUND_HALF_UP)


def _js_number(value: float) -> Decimal:
    """A JavaScript number as decimal.js reads it: by its shortest repr."""
    return Decimal(repr(value))


def _scaled(raw: int, factor: float) -> int:
    """``new Decimal(raw).mul(factor).toFixed(0)``: the product rounded to 20
    significant digits, then to a whole number, both half up."""
    return int(
        _JS.multiply(Decimal(raw), _js_number(factor)).to_integral_value(ROUND_HALF_UP)
    )


def _fees(pool: "Pool") -> tuple[Optional[tuple[int, int]], Optional[tuple[int, int]]]:
    """Each side's Token-2022 transfer fee in force, ``(bps, maximum)``."""
    return pool.mint_a.transfer_fee, pool.mint_b.transfer_fee


@dataclass(frozen=True)
class Pool:
    """A pool read at one slot: its bytes, its fields and its mints."""

    address: str
    data: bytes
    fields: dict[str, Any]
    mint_a: accounts.Mint
    mint_b: accounts.Mint
    slot: int

    def mint(self, address: str) -> accounts.Mint:
        if address == self.mint_a.address:
            return self.mint_a
        if address == self.mint_b.address:
            return self.mint_b
        raise IntentError(f"{address} is not a side of DAMM v2 pool {self.address}")

    def price(self) -> Decimal:
        """Token B per token A, in token units, from the sqrt price."""
        return Decimal(
            native.damm_price(self.data, self.mint_a.decimals, self.mint_b.decimals)
        )


def _account(found: dict[str, Optional[Account]], key: str, what: str) -> Account:
    account = found.get(key)
    if account is None:
        raise IntentError(f"{what} {key} does not exist")
    return account


async def read_pool(rpc: Rpc, address: str) -> Pool:
    """``address`` as a DAMM v2 pool, with both its mints."""
    slot, found = await accounts.read(rpc, [address])
    account = _account(found, address, "DAMM v2 pool")
    if account.owner != PROGRAM_ID:
        raise IntentError(f"{address} is not a DAMM v2 pool (owner {account.owner})")
    fields = native.damm_pool(account.data)
    mints = await accounts.mints(rpc, [fields["token_a_mint"], fields["token_b_mint"]])
    return Pool(
        address=address,
        data=account.data,
        fields=fields,
        mint_a=mints[fields["token_a_mint"]],
        mint_b=mints[fields["token_b_mint"]],
        slot=slot,
    )


async def current_point(rpc: Rpc, pool: Pool) -> int:
    """The pool's clock, from the Clock sysvar as the program reads it: the
    slot, or its unix time for a timestamp-activated pool."""
    now = await accounts.clock(rpc)
    if pool.fields["activation_type"] == ACTIVATION_SLOT:
        return now.slot
    return now.unix_timestamp


@dataclass(frozen=True)
class Position:
    """A position read with its pool, and the account holding its NFT."""

    address: str
    data: bytes
    fields: dict[str, Any]
    pool: Pool


async def read_position(rpc: Rpc, address: str, owner: str) -> Position:
    """``address`` as a DAMM v2 position that ``owner`` holds, with its pool.
    Refused unless ``owner`` holds its NFT."""
    _, found = await accounts.read(rpc, [address])
    account = _account(found, address, "DAMM v2 position")
    if account.owner != PROGRAM_ID:
        raise IntentError(
            f"{address} is not a DAMM v2 position (owner {account.owner})"
        )
    fields = native.damm_position(account.data)
    nft_account = fields["position_nft_account"]
    _, held = await accounts.read(rpc, [nft_account])
    holding = accounts.token_account(held.get(nft_account))
    if holding is None or holding.owner != owner or holding.amount != 1:
        raise IntentError(f"{owner} does not hold DAMM v2 position {address}")
    pool = await read_pool(rpc, fields["pool"])
    _, found = await accounts.read(rpc, [address])
    data = _account(found, address, "DAMM v2 position").data
    return Position(address, data, native.damm_position(data), pool)


async def vestings(rpc: Rpc, position: str) -> list[str]:
    """The vesting accounts locking part of ``position``'s liquidity."""
    found = await rpc.call(
        "getProgramAccounts",
        [
            PROGRAM_ID,
            {
                "encoding": "base64",
                "commitment": "confirmed",
                "dataSlice": {"offset": 0, "length": 0},
                "filters": [
                    {"dataSize": VESTING_SIZE},
                    {"memcmp": {"offset": 8, "bytes": position}},
                ],
            },
        ],
    )
    return sorted(item["pubkey"] for item in found)


async def positions_of(rpc: Rpc, owner: str) -> list[Position]:
    """Every DAMM v2 position ``owner`` holds: each Token-2022 NFT it holds
    whose mint names a position of the program."""
    held = await rpc.call(
        "getTokenAccountsByOwner",
        [
            owner,
            {"programId": TOKEN_2022_PROGRAM},
            {"encoding": "base64", "commitment": "confirmed"},
        ],
    )
    candidates = []
    for item in held["value"]:
        token = accounts.token_account(accounts.parse(item["account"]))
        if token is not None and token.amount == 1:
            position, _ = native.damm_position_addresses(token.mint)
            candidates.append(position)
    if not candidates:
        return []
    _, found = await accounts.read(rpc, candidates)
    out = []
    for address in candidates:
        account = found.get(address)
        if account is not None and account.owner == PROGRAM_ID:
            out.append(await read_position(rpc, address, owner))
    return out


async def pool_view(rpc: Rpc, address: str) -> dict[str, Any]:
    """A pool as a pool-info shows it: its price (token B per token A) and
    the reserves it trades on, in token units."""
    pool = await read_pool(rpc, address)
    return {
        "address": pool.address,
        "baseTokenAddress": pool.mint_a.address,
        "quoteTokenAddress": pool.mint_b.address,
        "price": float(pool.price()),
        "baseTokenAmount": float(
            _units(pool.fields["token_a_amount"], pool.mint_a.decimals)
        ),
        "quoteTokenAmount": float(
            _units(pool.fields["token_b_amount"], pool.mint_b.decimals)
        ),
    }


def position_view(position: Position) -> dict[str, Any]:
    """A position as a position-info shows it: what all its liquidity — locked
    or not — is worth in each token now, its unclaimed fees, in token units;
    the pool's price; and how much of the liquidity is locked. A DAMM v2 pool
    is one range, so a position has no range of its own."""
    pool, f = position.pool, position.fields
    locked = f["vested_liquidity"] + f["permanent_locked_liquidity"]
    total = f["unlocked_liquidity"] + locked
    out_a, out_b = (
        native.damm_withdraw_quote(pool.data, total, *_fees(pool)) if total else (0, 0)
    )
    fee_a, fee_b = native.damm_unclaimed_fees(pool.data, position.data)
    return {
        "address": position.address,
        "poolAddress": pool.address,
        "baseTokenAddress": pool.mint_a.address,
        "quoteTokenAddress": pool.mint_b.address,
        "baseTokenAmount": float(_units(out_a, pool.mint_a.decimals)),
        "quoteTokenAmount": float(_units(out_b, pool.mint_b.decimals)),
        "baseFeeAmount": float(_units(fee_a, pool.mint_a.decimals)),
        "quoteFeeAmount": float(_units(fee_b, pool.mint_b.decimals)),
        "price": float(pool.price()),
        "lockedPct": float(Decimal(locked) / Decimal(total) * 100) if total else 0.0,
    }


class MeteoraDamm:
    name = "meteora_amm"
    program_ids = {PROGRAM_ID: PROGRAM_NAME}
    discriminators = {
        PROGRAM_ID: {bytes(d): n for n, d in native.damm_discriminators()}
    }
    #: A position spans its pool's whole range: an open takes no prices.
    takes_range = False

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        if isinstance(intent, Swap):
            return await self._quote_swap(intent, ctx)
        if isinstance(intent, Liquidity):
            return await self._quote_lp(intent, ctx)
        raise IntentError(f"Meteora DAMM v2 does not build a {type(intent).__name__}")

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        d = quote.details
        action = d["action"]
        pool_data = base64.b64decode(d["pool_data"])
        if action == "swap":
            ixs = native.damm_swap_ix(
                d["pool"],
                pool_data,
                intent.owner,
                d["input_mint"],
                d["mode"],
                d["amount_0"],
                d["amount_1"],
                d["sysvar_instructions"],
            )
            return _built(ixs)
        if action == "open":
            nft = Keypair()
            ixs = native.damm_create_position_ix(
                d["pool"],
                pool_data,
                intent.owner,
                str(nft.pubkey()),
                d["liquidity_delta"],
                d["threshold_a"],
                d["threshold_b"],
                d["max_a"],
                d["max_b"],
            )
            # A DAMM v2 position is the account its NFT's mint derives.
            position, _ = native.damm_position_addresses(str(nft.pubkey()))
            return _built(
                ixs,
                signers=[nft],
                created={"position": position},
            )
        if action == "add":
            ixs = native.damm_add_liquidity_ix(
                d["pool"],
                pool_data,
                intent.owner,
                d["position"],
                d["nft_account"],
                d["liquidity_delta"],
                d["threshold_a"],
                d["threshold_b"],
                d["max_a"],
                d["max_b"],
            )
            return _built(ixs)
        if action == "remove":
            ixs = native.damm_remove_liquidity_ix(
                d["pool"],
                pool_data,
                intent.owner,
                d["position"],
                d["nft_account"],
                d["liquidity_delta"],
                d["threshold_a"],
                d["threshold_b"],
                d["vestings"],
            )
            return _built(ixs)
        if action == "close":
            ixs = native.damm_close_position_ix(
                d["pool"],
                pool_data,
                intent.owner,
                d["position"],
                base64.b64decode(d["position_data"]),
                d["nft_account"],
                d["threshold_a"],
                d["threshold_b"],
                d["vestings"],
            )
            return _built(ixs)
        if action == "collect":
            ixs = native.damm_claim_position_fee_ix(
                d["pool"],
                pool_data,
                intent.owner,
                intent.fee_payer,
                d["position"],
                d["nft_account"],
            )
            return _built(ixs)
        raise IntentError(f"unknown DAMM v2 quote action {action!r}")

    async def _quote_swap(self, intent: Swap, ctx: Context) -> Quote:
        if intent.poolAddress is None:
            raise IntentError(
                "a Meteora DAMM v2 swap names its poolAddress: the module does not look pools up"
            )
        pool = await read_pool(ctx.rpc, intent.poolAddress)
        sides = {pool.mint_a.address, pool.mint_b.address}
        if {intent.tokenIn, intent.tokenOut} != sides:
            raise IntentError(
                f"DAMM v2 pool {pool.address} trades {sorted(sides)}, "
                f"not {intent.tokenIn} for {intent.tokenOut}"
            )
        a_to_b = intent.tokenIn == pool.mint_a.address
        fixed = pool.mint(intent.tokenOut if not intent.exactIn else intent.tokenIn)
        amount = _raw(intent.amount, fixed.decimals, "amount")
        mode = "exact_out" if not intent.exactIn else "exact_in"
        gross = amount
        point = await current_point(ctx.rpc, pool)
        q = native.damm_swap_quote(
            pool.data,
            point,
            a_to_b,
            mode,
            amount,
            in_bps(intent.slippagePct),
            pool.mint_a.decimals,
            pool.mint_b.decimals,
            *_fees(pool),
        )
        if not intent.exactIn:
            amount_0, amount_1 = amount, q["maximum_amount_in"]
        else:
            amount_0, amount_1 = amount, q["minimum_amount_out"]
        return Quote(
            adapter=self.name,
            details={
                "action": "swap",
                "pool": pool.address,
                "pool_data": _b64(pool.data),
                "slot": pool.slot,
                "current_point": point,
                "input_mint": intent.tokenIn,
                "output_mint": intent.tokenOut,
                "mode": mode,
                "amount_0": amount_0,
                "amount_1": amount_1,
                "sysvar_instructions": q["rate_limiter_applied"],
                "price_impact_pct": q["price_impact_pct"],
                "trading_fee": q["trading_fee"],
                # An exact-out swap's: the most its slippage lets it spend.
                **({} if intent.exactIn else {"max_in": q["maximum_amount_in"]}),
            },
            in_amount=gross if intent.exactIn else q["amount_in"],
            out_amount=q["amount_out"],
            min_out=q["minimum_amount_out"],
        )

    async def _quote_lp(self, intent: Liquidity, ctx: Context) -> Quote:
        if intent.action == "open":
            pool = await read_pool(ctx.rpc, intent.poolAddress)
            return await self._deposit_quote(ctx, intent, pool, {"action": "open"})
        position = await read_position(ctx.rpc, intent.positionAddress, intent.owner)
        pool = position.pool
        if pool.address != intent.poolAddress:
            raise IntentError(
                f"DAMM v2 position {position.address} is in pool {pool.address}, "
                f"not {intent.poolAddress}"
            )
        common = {
            "pool": pool.address,
            "pool_data": _b64(pool.data),
            "slot": pool.slot,
            "position": position.address,
            "nft_account": position.fields["position_nft_account"],
        }
        if intent.action == "add":
            return await self._deposit_quote(
                ctx, intent, pool, {"action": "add", **common}
            )
        if intent.action == "collect":
            fee_a, fee_b = native.damm_unclaimed_fees(pool.data, position.data)
            return Quote(
                adapter=self.name,
                details={"action": "collect", **common, "fee_a": fee_a, "fee_b": fee_b},
            )
        # remove or close: what the position's unlocked liquidity withdraws.
        if slippage_bps_of(intent) is None:
            raise IntentError(f"an LP {intent.action} on DAMM v2 names its slippagePct")
        unlocked = position.fields["unlocked_liquidity"]
        full = intent.action == "close" or intent.percentageToRemove == 100
        # An empty position (no liquidity at all) still closes: the close
        # claims its fees and returns its rent, with nothing to withdraw.
        empty = (
            unlocked == 0
            and intent.action == "close"
            and not (
                position.fields["vested_liquidity"]
                or position.fields["permanent_locked_liquidity"]
            )
        )
        if unlocked == 0 and not empty:
            raise IntentError(
                f"DAMM v2 position {position.address} has no unlocked liquidity"
            )
        if full and position.fields["vested_liquidity"] > 0:
            raise IntentError(
                f"DAMM v2 position {position.address} still holds vesting liquidity and cannot "
                "be closed yet: remove part of it, and close once the vesting completes"
            )
        delta = (
            unlocked
            if full
            else _scaled(unlocked, float(intent.percentageToRemove) / 100)
        )
        out_a, out_b = (
            native.damm_withdraw_quote(pool.data, delta, *_fees(pool))
            if delta
            else (0, 0)
        )
        down = 1 - slippage_bps_of(intent) / 100 / 100
        return Quote(
            adapter=self.name,
            details={
                "action": "close" if full else "remove",
                **common,
                "position_data": _b64(position.data),
                "liquidity_delta": delta,
                "out_a": out_a,
                "out_b": out_b,
                "threshold_a": _scaled(out_a, down),
                "threshold_b": _scaled(out_b, down),
                "vestings": await vestings(ctx.rpc, position.address),
            },
            out_amount=None,
        )

    async def _deposit_quote(
        self, ctx: Context, intent: Liquidity, pool: Pool, details: dict
    ) -> Quote:
        """A two-sided deposit at the pool's price: the side that yields less
        liquidity limits it, the other side follows (the SDK's
        ``getLiquidityQuote``), and both have ``slippage_bps`` of headroom.

        Deliberately unlike the SDK, whose limiting side has none — so any
        move of the price against it between the quote and the landing fails
        the deposit (``ExceededSlippage``) — the liquidity is sized on the
        limiting amount less the slippage: the deposit never takes more of
        either side than asked (or, for the side that follows, than its
        quote plus the slippage)."""
        if intent.baseTokenAmount is None or intent.quoteTokenAmount is None:
            raise IntentError(
                "a DAMM v2 deposit names both baseTokenAmount and quoteTokenAmount: the pool takes "
                "both at its price, and the smaller side limits it"
            )
        a, b = pool.mint_a.address, pool.mint_b.address
        most = {
            a: _raw(
                intent.baseTokenAmount, pool.mint_a.decimals, "baseTokenAmount"
            ),
            b: _raw(
                intent.quoteTokenAmount, pool.mint_b.decimals, "quoteTokenAmount"
            ),
        }
        base, quote = most[a], most[b]
        from_a = native.damm_deposit_quote(pool.data, base, True, *_fees(pool))
        from_b = native.damm_deposit_quote(pool.data, quote, False, *_fees(pool))
        up = 1 + slippage_bps_of(intent) / 100 / 100
        down = 1 - slippage_bps_of(intent) / 100 / 100
        if from_a[0] <= from_b[0]:
            # Token A limits the deposit: sized on all of it less the slippage.
            sized = _scaled(base, down)
            liquidity, amount_b = native.damm_deposit_quote(
                pool.data, sized, True, *_fees(pool)
            )
            q = {
                "liquidity_delta": liquidity,
                "amount_a": sized,
                "amount_b": amount_b,
                "max_a": base,
                "max_b": _scaled(amount_b, up),
            }
        else:
            sized = _scaled(quote, down)
            liquidity, amount_a = native.damm_deposit_quote(
                pool.data, sized, False, *_fees(pool)
            )
            q = {
                "liquidity_delta": liquidity,
                "amount_a": amount_a,
                "amount_b": sized,
                "max_a": _scaled(amount_a, up),
                "max_b": quote,
            }
        if q["liquidity_delta"] == 0:
            raise IntentError("the deposit is worth no liquidity: increase the amounts")
        return Quote(
            adapter=self.name,
            details={
                **details,
                "pool": pool.address,
                "pool_data": _b64(pool.data),
                "slot": pool.slot,
                "liquidity_delta": q["liquidity_delta"],
                "amount_a": q["amount_a"],
                "amount_b": q["amount_b"],
                "max_a": q["max_a"],
                "max_b": q["max_b"],
                # The program's thresholds on a deposit are its maxima.
                "threshold_a": q["max_a"],
                "threshold_b": q["max_b"],
            },
            in_amount=None,
            deposits={
                pool.mint_a.address: q["amount_a"],
                pool.mint_b.address: q["amount_b"],
            },
        )


def _built(
    ixs: list,
    signers: Optional[list[Keypair]] = None,
    created: Optional[dict[str, str]] = None,
) -> Built:
    return Built(
        steps=[
            Step(
                instructions=[to_solders(ix) for ix in ixs],
                signers=signers or [],
            )
        ],
        created=created or {},
    )


REGISTRY.register(MeteoraDamm())
