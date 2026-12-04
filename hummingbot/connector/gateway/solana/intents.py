"""What a caller asks the transaction module to build.

An intent names the wallet whose tokens move (``walletAddress``) and who pays
the network fee (``fee_payer``). Every intent is validated when it is made:
addresses parse, amounts are positive and finite in **token units** (``1.5``
USDC, never ``1500000``), and the fields an action needs are there.

A swap intent is the request of the Gateway route that matches it, under
Gateway's field names, types and units (``ExecuteRouterSwap`` is
``POST /trading/router/execute-swap``).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any, ClassVar, Literal, Mapping, Optional

from solders.pubkey import Pubkey

#: The largest slippage an intent may ask for, in bps.
MAX_SLIPPAGE_BPS = 5_000
#: The one chain and network the module builds for, as Gateway names it.
CHAIN_NETWORK = "solana-mainnet-beta"
#: The largest slippage an intent may ask for, in percent.
MAX_SLIPPAGE_PCT = Decimal(MAX_SLIPPAGE_BPS) / 100
#: The most a token amount can be, in raw units: an SPL amount is a u64.
U64_MAX = 2**64 - 1

Side = Literal["BUY", "SELL"]


class IntentError(ValueError):
    """An intent that cannot be built as asked."""


def _address(value: Any, what: str) -> str:
    try:
        return str(Pubkey.from_string(value))
    except (ValueError, TypeError):
        raise IntentError(f"{what} is not a Solana address: {value!r}") from None


def _amount(value: Any, what: str) -> Decimal:
    """A positive, finite amount in token units. A float is read by its
    shortest repr (``0.1`` is 0.1, not 0.1000000000000000055…)."""
    if isinstance(value, bool):
        raise IntentError(f"{what} must be a number of tokens, got {value!r}")
    try:
        amount = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise IntentError(f"{what} must be a number of tokens, got {value!r}") from None
    if not amount.is_finite() or amount <= 0:
        raise IntentError(f"{what} must be a positive number of tokens, got {value!r}")
    return amount


def raw_units(amount: Decimal, decimals: int, what: str, rounding: str = ROUND_DOWN) -> int:
    """``amount`` token units in raw units of ``decimals``, rounded by
    ``rounding``; refused when it is not finite, or more than a token amount
    can hold (a u64) once scaled."""
    if not amount.is_finite():
        raise IntentError(f"{what} must be a finite number of tokens, got {amount}")
    raw = int(amount.scaleb(decimals).to_integral_value(rounding=rounding))
    if raw > U64_MAX:
        raise IntentError(
            f"{what} {amount} is more than a token amount can hold "
            f"({U64_MAX} raw units at {decimals} decimals)"
        )
    return raw


def _slippage_pct(value: Any) -> Decimal:
    """A slippage in percent, as Gateway takes it: above 0, at most
    :data:`MAX_SLIPPAGE_PCT`, and a whole number of bps (the venues and
    routers take bps)."""
    if isinstance(value, bool):
        raise IntentError(f"slippagePct must be a number, got {value!r}")
    try:
        pct = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise IntentError(f"slippagePct must be a number, got {value!r}") from None
    if not pct.is_finite() or not 0 < pct <= MAX_SLIPPAGE_PCT:
        raise IntentError(
            f"slippagePct must be above 0 and at most {MAX_SLIPPAGE_PCT}, got {value!r}"
        )
    if (pct * 100) % 1:
        raise IntentError(
            f"slippagePct {value!r} is not a whole number of bps: give at most two "
            "decimal places (0.5 is 50 bps)"
        )
    return pct


def in_bps(pct: Decimal) -> int:
    """A validated ``slippagePct`` in whole bps, as the routers and venues take it."""
    return int(pct * 100)


#: The least an LP remove may take of a position, in percent.
MIN_REMOVE_PCT = Decimal("0.01")


class NothingToClaim(IntentError):
    """A claim whose claimer is owed nothing right now."""


def share_of(held: int, percentage: Decimal) -> int:
    """``percentage`` of ``held`` whole units, rounded down, in exact integer
    arithmetic: a u128 liquidity has more digits than a Decimal keeps (28),
    and 100% of it rounded there can be more than is held."""
    numerator, denominator = percentage.as_integer_ratio()
    return held * numerator // (denominator * 100)


def _optional_amount(value: Any, what: str) -> Optional[Decimal]:
    return None if value is None else _amount(value, what)


@dataclass(frozen=True, kw_only=True)
class Intent:
    """What every intent carries: the chain, the wallet whose tokens move and
    who pays the network fee. ``kind`` names the operation."""

    chainNetwork: str
    walletAddress: str
    fee_payer: str

    kind: ClassVar[str] = ""
    #: The Gateway route this intent's request is (``POST /trading/...``).
    route: ClassVar[str] = ""

    def __post_init__(self) -> None:
        if self.chainNetwork != CHAIN_NETWORK:
            raise IntentError(
                f"chainNetwork must be {CHAIN_NETWORK!r}: the module builds for Solana "
                f"mainnet only, got {self.chainNetwork!r}"
            )
        object.__setattr__(self, "walletAddress", _address(self.walletAddress, "walletAddress"))
        object.__setattr__(self, "fee_payer", _address(self.fee_payer, "fee_payer"))
        self._validate()

    def _validate(self) -> None:
        """The checks particular to one intent."""

    @property
    def owner(self) -> str:
        return self.walletAddress


def _adapter_of(intent: Any) -> str:
    """The adapter that builds ``intent``: its ``connector``'s, by its route's table."""
    if intent.connector not in intent.connectors:
        raise IntentError(
            f"{intent.route} takes connector {', '.join(sorted(intent.connectors))}, not {intent.connector!r}"
        )
    return intent.connectors[intent.connector]


@dataclass(frozen=True, kw_only=True)
class Swap(Intent):
    """A swap, as Gateway's execute-swap routes take it: ``side`` SELL sells
    ``amount`` of ``baseToken`` for ``quoteToken`` (exact in); BUY buys
    ``amount`` of ``baseToken`` with ``quoteToken`` (exact out). Tokens are
    mint addresses. ``slippagePct`` is required: there is no default."""

    baseToken: str
    quoteToken: str
    amount: Decimal
    side: Side
    slippagePct: Decimal

    kind: ClassVar[str] = "swap"

    @property
    def tokenIn(self) -> str:
        """The mint the swap spends."""
        return self.baseToken if self.side == "SELL" else self.quoteToken

    @property
    def tokenOut(self) -> str:
        """The mint the swap receives."""
        return self.quoteToken if self.side == "SELL" else self.baseToken

    @property
    def exactIn(self) -> bool:
        """Whether ``amount`` is what the swap spends (SELL), not what it
        receives (BUY)."""
        return self.side == "SELL"

    def _validate(self) -> None:
        object.__setattr__(self, "baseToken", _address(self.baseToken, "baseToken"))
        object.__setattr__(self, "quoteToken", _address(self.quoteToken, "quoteToken"))
        if self.baseToken == self.quoteToken:
            raise IntentError("a swap needs two different tokens")
        if self.side not in ("BUY", "SELL"):
            raise IntentError(f"side is BUY or SELL, not {self.side!r}")
        object.__setattr__(self, "amount", _amount(self.amount, "amount"))
        object.__setattr__(self, "slippagePct", _slippage_pct(self.slippagePct))
        self._validate_route()

    def _validate_route(self) -> None:
        """The checks of one route."""


@dataclass(frozen=True, kw_only=True)
class ExecuteRouterSwap(Swap):
    """``POST /trading/router/execute-swap``: a swap through an aggregator.
    ``connector`` names the router adapter that builds it (jupiter, dflow)."""

    connector: str

    route: ClassVar[str] = "/trading/router/execute-swap"

    @property
    def adapter(self) -> Optional[str]:
        return self.connector


@dataclass(frozen=True, kw_only=True)
class _PoolSwap(Swap):
    """A swap in one pool, ``poolAddress``. The adapters never look a pool up
    from the tokens: the caller names it."""

    connector: str
    poolAddress: Optional[str] = None

    connectors: ClassVar[Mapping[str, str]] = {}

    @property
    def adapter(self) -> str:
        return _adapter_of(self)

    def _validate_route(self) -> None:
        self.adapter  # noqa: B018 - refuses a connector the route does not take
        if self.poolAddress is not None:
            object.__setattr__(
                self, "poolAddress", _address(self.poolAddress, "poolAddress")
            )


@dataclass(frozen=True, kw_only=True)
class ExecuteClmmSwap(_PoolSwap):
    """``POST /trading/clmm/execute-swap``: a swap in a concentrated pool."""

    route: ClassVar[str] = "/trading/clmm/execute-swap"
    connectors: ClassVar[Mapping[str, str]] = {
        "meteora": "meteora_clmm",
        "meteora_pro": "meteora_pro_clmm",
        "raydium": "raydium_clmm",
        "orca": "orca_clmm",
    }


@dataclass(frozen=True, kw_only=True)
class ExecuteAmmSwap(_PoolSwap):
    """``POST /trading/amm/execute-swap``: a swap in a constant-product pool."""

    route: ClassVar[str] = "/trading/amm/execute-swap"
    connectors: ClassVar[Mapping[str, str]] = {
        "meteora": "meteora_amm",
        "raydium": "raydium_amm",
    }


def made(cls: type[Intent], fields: Mapping[str, Any]) -> Any:
    """``cls`` made of ``fields``: a field it needs and is not given, or one
    it does not take, is refused by name."""
    import dataclasses

    known = {f.name: f for f in dataclasses.fields(cls)}
    unknown = sorted(set(fields) - set(known))
    if unknown:
        raise IntentError(f"{cls.route or cls.__name__} takes no {', '.join(unknown)}")
    missing = [
        name
        for name, f in known.items()
        if name not in fields
        and f.default is dataclasses.MISSING
        and f.default_factory is dataclasses.MISSING
    ]
    if missing:
        raise IntentError(f"{cls.route or cls.__name__} needs {', '.join(missing)}")
    return cls(**fields)


#: Each pool, curve and launch swap route's intent, by the adapter that


LpAction = Literal["open", "add", "remove", "close", "collect"]
#: Meteora DLMM's deposit strategies, as Gateway's ``strategyType`` numbers
#: them (the SDK's ``StrategyType``): 0 Spot, 1 Curve, 2 BidAsk. Gateway
#: documents 0 and 1; the module builds all three.
STRATEGY_TYPES = {"spot": 0, "curve": 1, "bid_ask": 2}


def check_on_grid(what: str, index: int, spacing: int, bound: int) -> None:
    """Refuse ``index`` unless it is a multiple of ``spacing`` within
    ``±bound``: the pool's grid. The refusal names the nearest valid
    indexes."""
    edge = bound // spacing * spacing
    if not -edge <= index <= edge:
        nearest = edge if index > 0 else -edge
        raise IntentError(
            f"{what} {index} is off the pool's grid: it is outside -{edge} to {edge}. "
            f"The nearest valid index is {nearest}"
        )
    if index % spacing:
        below = index // spacing * spacing
        raise IntentError(
            f"{what} {index} is not on the pool's tick spacing of {spacing}: the "
            f"nearest valid ticks are {below} and {below + spacing}"
        )


def _optional(intent: Any, names: tuple[str, ...]) -> None:
    for name in names:
        object.__setattr__(intent, name, _optional_amount(getattr(intent, name), name))


def _deposits(intent: Any) -> None:
    """A deposit names ``baseTokenAmount``, ``quoteTokenAmount`` or both."""
    _optional(intent, ("baseTokenAmount", "quoteTokenAmount"))
    if intent.baseTokenAmount is None and intent.quoteTokenAmount is None:
        raise IntentError(
            f"{intent.route} deposits baseTokenAmount, quoteTokenAmount or both"
        )


def _strategy_type(intent: Any) -> None:
    value = intent.strategyType
    if value is not None and (
        isinstance(value, bool) or value not in STRATEGY_TYPES.values()
    ):
        raise IntentError(
            "strategyType is 0 (Spot), 1 (Curve) or 2 (BidAsk), not " f"{value!r}"
        )


def _percentage(intent: Any) -> None:
    pct = _amount(intent.percentageToRemove, "percentageToRemove")
    if pct > 100:
        raise IntentError(f"percentageToRemove is at most 100, not {pct}")
    if pct < MIN_REMOVE_PCT:
        raise IntentError(
            f"a remove of {pct}% is less than {MIN_REMOVE_PCT}% (1 bps), the least "
            f"a venue removes: it would remove nothing. Remove {MIN_REMOVE_PCT}% or more"
        )
    object.__setattr__(intent, "percentageToRemove", pct)


def slippage_bps_of(intent: Any) -> Optional[int]:
    """An LP intent's ``slippagePct`` in whole bps, as the venues take it;
    ``None`` when it names none (or its route takes none)."""
    pct = getattr(intent, "slippagePct", None)
    return None if pct is None else in_bps(pct)


@dataclass(frozen=True, kw_only=True)
class Liquidity(Intent):
    """A liquidity route's intent: ``action`` (open, add, remove, collect,
    close) is what its adapter builds."""

    connector: str

    action: ClassVar[LpAction]
    connectors: ClassVar[Mapping[str, str]] = {}

    @property
    def adapter(self) -> str:
        return _adapter_of(self)

    @property
    def kind(self) -> str:  # type: ignore[override]
        return f"lp_{self.action}"

    @property
    def has_range(self) -> bool:
        return False

    def _validate(self) -> None:
        self.adapter  # noqa: B018 - refuses a connector the route does not take
        for name in ("poolAddress", "positionAddress"):
            value = getattr(self, name, None)
            if value is not None:
                object.__setattr__(self, name, _address(value, name))
        if getattr(self, "slippagePct", None) is not None:
            object.__setattr__(self, "slippagePct", _slippage_pct(self.slippagePct))
        self._check()

    def _check(self) -> None:
        """The checks of one route."""


CLMM_CONNECTORS: Mapping[str, str] = {
    "meteora": "meteora_clmm",
    "meteora_pro": "meteora_pro_clmm",
    "raydium": "raydium_clmm",
    "orca": "orca_clmm",
}
AMM_CONNECTORS: Mapping[str, str] = {
    "meteora": "meteora_amm",
    "raydium": "raydium_amm",
}


@dataclass(frozen=True, kw_only=True)
class OpenClmmPosition(Liquidity):
    """``POST /trading/clmm/open``: a position in ``poolAddress`` with
    ``baseTokenAmount`` and/or ``quoteTokenAmount`` over ``[lowerPrice,
    upperPrice]`` (quote per base). The module also takes (Gateway does not):

    - a one-sided open with its inner edge left out (:attr:`from_price`): the
      adapter starts the range at the pool's price as its quote reads it;
    - ``lower_index``/``upper_index`` in place of the prices: the pool's own
      grid, bin ids (DLMM) or ticks (Raydium CLMM, Orca), built as given.

    ``strategyType`` spreads a DLMM deposit (:data:`STRATEGY_TYPES`, Spot
    when none). ``slippagePct`` is required: there is no default."""

    poolAddress: str
    lowerPrice: Optional[Decimal] = None
    upperPrice: Optional[Decimal] = None
    baseTokenAmount: Optional[Decimal] = None
    quoteTokenAmount: Optional[Decimal] = None
    slippagePct: Decimal
    strategyType: Optional[int] = None
    #: The range's first and last bin id (DLMM), or its lower and upper tick
    #: (Raydium CLMM, Orca): in place of the prices, both or neither.
    lower_index: Optional[int] = None
    upper_index: Optional[int] = None

    action: ClassVar[LpAction] = "open"
    route: ClassVar[str] = "/trading/clmm/open"
    connectors: ClassVar[Mapping[str, str]] = CLMM_CONNECTORS

    @property
    def has_range(self) -> bool:
        return (
            self.lowerPrice is not None
            or self.upperPrice is not None
            or self.lower_index is not None
        )

    @property
    def by_index(self) -> bool:
        """Whether the range is the pool's indexes, not prices."""
        return self.lower_index is not None

    @property
    def from_price(self) -> Optional[str]:
        """The edge an open left to the pool's price: ``upperPrice`` for a
        quote-only deposit with no upperPrice (a bid, from the price down),
        ``lowerPrice`` for a base-only one with no lowerPrice (from the price
        up); None when the call named both edges, or neither."""
        if self.lowerPrice is not None and self.upperPrice is None:
            return "upperPrice"
        if self.upperPrice is not None and self.lowerPrice is None:
            return "lowerPrice"
        return None

    def _check(self) -> None:
        _deposits(self)
        _optional(self, ("lowerPrice", "upperPrice"))
        _strategy_type(self)
        indexes = (self.lower_index, self.upper_index)
        if any(i is not None for i in indexes):
            if any(
                i is None or isinstance(i, bool) or not isinstance(i, int)
                for i in indexes
            ):
                raise IntentError(
                    "a range by index names lower_index and upper_index, both integers"
                )
            if self.lowerPrice is not None or self.upperPrice is not None:
                raise IntentError(
                    "a range is prices or indexes, not both: leave lowerPrice and "
                    "upperPrice out when it names lower_index and upper_index"
                )
            if self.lower_index > self.upper_index:
                raise IntentError(
                    f"lower_index ({self.lower_index}) must not be above upper_index "
                    f"({self.upper_index})"
                )
        if self.from_price == "upperPrice" and not (
            self.quoteTokenAmount is not None and self.baseTokenAmount is None
        ):
            raise IntentError(
                "a range with no upperPrice runs from the price down: it takes "
                "quoteTokenAmount alone; name upperPrice for any other deposit"
            )
        if self.from_price == "lowerPrice" and not (
            self.baseTokenAmount is not None and self.quoteTokenAmount is None
        ):
            raise IntentError(
                "a range with no lowerPrice runs from the price up: it takes "
                "baseTokenAmount alone; name lowerPrice for any other deposit"
            )
        if (
            self.lowerPrice is not None
            and self.upperPrice is not None
            and not self.lowerPrice < self.upperPrice
        ):
            raise IntentError(
                f"lowerPrice ({self.lowerPrice}) must be below upperPrice "
                f"({self.upperPrice})"
            )


@dataclass(frozen=True, kw_only=True)
class AddClmmLiquidity(Liquidity):
    """``POST /trading/clmm/add``: ``baseTokenAmount`` and/or
    ``quoteTokenAmount`` into ``positionAddress``, over its own range."""

    positionAddress: str
    baseTokenAmount: Optional[Decimal] = None
    quoteTokenAmount: Optional[Decimal] = None
    slippagePct: Decimal
    strategyType: Optional[int] = None

    action: ClassVar[LpAction] = "add"
    route: ClassVar[str] = "/trading/clmm/add"
    connectors: ClassVar[Mapping[str, str]] = CLMM_CONNECTORS

    def _check(self) -> None:
        _deposits(self)
        _strategy_type(self)


@dataclass(frozen=True, kw_only=True)
class RemoveClmmLiquidity(Liquidity):
    """``POST /trading/clmm/remove``: ``percentageToRemove`` (above 0 to 100)
    of ``positionAddress``'s liquidity. Raydium CLMM and Orca need
    ``slippagePct``; DLMM takes none."""

    positionAddress: str
    percentageToRemove: Decimal
    slippagePct: Optional[Decimal] = None

    action: ClassVar[LpAction] = "remove"
    route: ClassVar[str] = "/trading/clmm/remove"
    connectors: ClassVar[Mapping[str, str]] = CLMM_CONNECTORS

    def _check(self) -> None:
        _percentage(self)


@dataclass(frozen=True, kw_only=True)
class CollectClmmFees(Liquidity):
    """``POST /trading/clmm/collect-fees``: ``positionAddress``'s fees (and
    rewards)."""

    positionAddress: str

    action: ClassVar[LpAction] = "collect"
    route: ClassVar[str] = "/trading/clmm/collect-fees"
    connectors: ClassVar[Mapping[str, str]] = CLMM_CONNECTORS


@dataclass(frozen=True, kw_only=True)
class CloseClmmPosition(Liquidity):
    """``POST /trading/clmm/close``: ``positionAddress`` emptied, its fees
    collected and its account closed."""

    positionAddress: str
    slippagePct: Optional[Decimal] = None

    action: ClassVar[LpAction] = "close"
    route: ClassVar[str] = "/trading/clmm/close"
    connectors: ClassVar[Mapping[str, str]] = CLMM_CONNECTORS


@dataclass(frozen=True, kw_only=True)
class AddAmmLiquidity(Liquidity):
    """``POST /trading/amm/add``: ``baseTokenAmount`` and/or
    ``quoteTokenAmount`` into ``poolAddress`` (Gateway requires both; a
    module venue takes the other side at the pool's ratio). On Meteora DAMM
    v2, whose positions are accounts, ``positionAddress`` names the one to
    add to, and none opens a new one ;
    Raydium CPMM holds the wallet's LP tokens, no position."""

    poolAddress: str
    baseTokenAmount: Optional[Decimal] = None
    quoteTokenAmount: Optional[Decimal] = None
    positionAddress: Optional[str] = None
    slippagePct: Decimal

    route: ClassVar[str] = "/trading/amm/add"
    connectors: ClassVar[Mapping[str, str]] = AMM_CONNECTORS

    @property
    def action(self) -> LpAction:  # type: ignore[override]
        if self.connector == "meteora" and self.positionAddress is None:
            return "open"
        return "add"

    def _check(self) -> None:
        _deposits(self)
        if self.connector != "meteora" and self.positionAddress is not None:
            raise IntentError(
                f"{self.adapter} holds the wallet's LP tokens, not a position: "
                "name the pool alone"
            )


@dataclass(frozen=True, kw_only=True)
class RemoveAmmLiquidity(Liquidity):
    """``POST /trading/amm/remove``: ``percentageToRemove`` of the wallet's
    liquidity in ``poolAddress``: of ``positionAddress`` on Meteora DAMM v2
    (required there), of its LP tokens on Raydium CPMM."""

    poolAddress: str
    positionAddress: Optional[str] = None
    percentageToRemove: Decimal
    slippagePct: Optional[Decimal] = None

    action: ClassVar[LpAction] = "remove"
    route: ClassVar[str] = "/trading/amm/remove"
    connectors: ClassVar[Mapping[str, str]] = AMM_CONNECTORS

    def _check(self) -> None:
        _percentage(self)
        _position_on_damm(self)


@dataclass(frozen=True, kw_only=True)
class CloseAmmPosition(Liquidity):
    """``positionAddress`` in ``poolAddress`` emptied and closed (Raydium
    CPMM: all the wallet's LP tokens, named by the pool). Gateway's AMM
    routes have no close: a module-only operation, shaped as
    ``/trading/clmm/close``."""

    poolAddress: str
    positionAddress: Optional[str] = None
    slippagePct: Optional[Decimal] = None

    action: ClassVar[LpAction] = "close"
    route: ClassVar[str] = ""
    connectors: ClassVar[Mapping[str, str]] = AMM_CONNECTORS

    def _check(self) -> None:
        _position_on_damm(self)


@dataclass(frozen=True, kw_only=True)
class CollectAmmFees(Liquidity):
    """A Meteora DAMM v2 position's fees: Gateway's AMM routes have none
    (a module-only operation, shaped as ``/trading/clmm/collect-fees``).
    Raydium CPMM keeps its fees in the pool: its adapter refuses it, saying so."""

    poolAddress: str
    positionAddress: Optional[str] = None

    action: ClassVar[LpAction] = "collect"
    route: ClassVar[str] = ""
    connectors: ClassVar[Mapping[str, str]] = AMM_CONNECTORS

    def _check(self) -> None:
        _position_on_damm(self)


def _position_on_damm(intent: Any) -> None:
    if intent.connector == "meteora" and intent.positionAddress is None:
        raise IntentError(
            "a Meteora DAMM v2 position is an account: name its positionAddress"
        )


@dataclass(frozen=True)
class OrderLevel:
    """One level of a limit order: ``amount`` of the order's token resting at
    ``price`` (quote per base), or at ``tick`` of the pool's grid in its place."""

    amount: Decimal
    price: Optional[Decimal] = None
    tick: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class LimitOrder(Intent):
    """A resting order inside a pool (Meteora DLMM Pro): ``action`` (open,
    cancel) is what its adapter builds. The module's own: Gateway has no
    limit-order route."""

    connector: str

    action: ClassVar[str]
    connectors: ClassVar[Mapping[str, str]] = {"meteora_pro": "meteora_pro_clmm"}

    @property
    def adapter(self) -> str:
        return _adapter_of(self)

    @property
    def kind(self) -> str:  # type: ignore[override]
        return f"limit_order_{self.action}"


@dataclass(frozen=True, kw_only=True)
class OpenLimitOrder(LimitOrder):
    """A limit order in ``poolAddress``: SELL rests the base token above the
    pool's price, BUY rests the quote token at or below it, on 1 to 25
    ``levels``. Each level's ``amount`` is of the token it rests."""

    poolAddress: str
    side: Side
    levels: tuple[OrderLevel, ...]

    action: ClassVar[str] = "open"
    route: ClassVar[str] = "/trading/clmm/open-limit-order"

    def _validate(self) -> None:
        self.adapter  # noqa: B018 - refuses a connector the route does not take
        object.__setattr__(self, "poolAddress", _address(self.poolAddress, "poolAddress"))
        if self.side not in ("BUY", "SELL"):
            raise IntentError(f"side is BUY or SELL, not {self.side!r}")
        if not self.levels:
            raise IntentError("a limit order names at least one level")
        checked = []
        for level in self.levels:
            if (level.price is None) == (level.tick is None):
                raise IntentError("a limit order level names its price or its tick, one of them")
            if level.tick is not None and (isinstance(level.tick, bool) or not isinstance(level.tick, int)):
                raise IntentError(f"a level's tick is an integer, not {level.tick!r}")
            checked.append(
                OrderLevel(
                    amount=_amount(level.amount, "a level's amount"),
                    price=None if level.price is None else _amount(level.price, "a level's price"),
                    tick=level.tick,
                )
            )
        object.__setattr__(self, "levels", tuple(checked))


@dataclass(frozen=True, kw_only=True)
class CancelLimitOrder(LimitOrder):
    """``orderAddress`` (the order's NFT mint) cancelled on every tick, paid
    out and closed."""

    orderAddress: str

    action: ClassVar[str] = "cancel"
    route: ClassVar[str] = "/trading/clmm/cancel-limit-order"

    def _validate(self) -> None:
        self.adapter  # noqa: B018 - refuses a connector the route does not take
        object.__setattr__(self, "orderAddress", _address(self.orderAddress, "orderAddress"))


@dataclass(frozen=True)
class ProRange:
    """One range of a Meteora DLMM Pro position, ``[lowerTick, upperTick)``,
    and the most of each token (token units) to put in it."""

    lowerTick: int
    upperTick: int
    baseTokenAmount: Decimal = Decimal(0)
    quoteTokenAmount: Decimal = Decimal(0)


@dataclass(frozen=True)
class ProSlotDeposit:
    """A deposit into slot ``slot`` of a Meteora DLMM Pro position."""

    slot: int
    baseTokenAmount: Decimal = Decimal(0)
    quoteTokenAmount: Decimal = Decimal(0)


def _checked_ranges(ranges: Any) -> tuple[ProRange, ...]:
    if not ranges:
        raise IntentError("name at least one range")
    out = []
    for r in ranges:
        for tick in (r.lowerTick, r.upperTick):
            if isinstance(tick, bool) or not isinstance(tick, int):
                raise IntentError(f"a range's ticks are integers, not {tick!r}")
        out.append(ProRange(
            lowerTick=r.lowerTick, upperTick=r.upperTick,
            baseTokenAmount=_non_negative(r.baseTokenAmount, "a range's baseTokenAmount"),
            quoteTokenAmount=_non_negative(r.quoteTokenAmount, "a range's quoteTokenAmount"),
        ))
    return tuple(out)


def _non_negative(value: Any, what: str) -> Decimal:
    amount = Decimal(str(value))
    if amount < 0 or not amount.is_finite():
        raise IntentError(f"{what} is a finite amount of zero or more, not {value!r}")
    return amount


def _slots(slots: Any) -> tuple[int, ...]:
    if not slots:
        raise IntentError("name at least one slot")
    for slot in slots:
        if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < 64:
            raise IntentError(f"a slot is an index from 0 to 63, not {slot!r}")
    if len(set(slots)) != len(slots):
        raise IntentError("name each slot once")
    return tuple(slots)


@dataclass(frozen=True, kw_only=True)
class ProPosition(Intent):
    """A Meteora DLMM Pro position action beyond Gateway's LP routes: ranges
    opened, added, deposited into, withdrawn from or removed, and a delegate
    granted. The module's own. ``walletAddress`` signs: the position's owner,
    or a delegate the owner approved."""

    connector: str
    #: The position's owner, when a delegate signs: found on chain if not given.
    ownerAddress: Optional[str] = None

    action: ClassVar[str]
    connectors: ClassVar[Mapping[str, str]] = {"meteora_pro": "meteora_pro_clmm"}

    @property
    def adapter(self) -> str:
        return _adapter_of(self)

    @property
    def kind(self) -> str:  # type: ignore[override]
        return f"pro_{self.action}"


@dataclass(frozen=True, kw_only=True)
class OpenProPosition(ProPosition):
    """A position of 1 to 45 ``ranges`` in ``poolAddress``, each funded."""

    poolAddress: str
    ranges: tuple[ProRange, ...]
    slippagePct: Decimal

    action: ClassVar[str] = "open"
    route: ClassVar[str] = "/trading/clmm/pro/open"

    def _validate(self) -> None:
        self.adapter  # noqa: B018 - refuses a connector the route does not take
        object.__setattr__(self, "poolAddress", _address(self.poolAddress, "poolAddress"))
        object.__setattr__(self, "ranges", _checked_ranges(self.ranges))
        object.__setattr__(self, "slippagePct", _amount(self.slippagePct, "slippagePct"))


@dataclass(frozen=True, kw_only=True)
class AddProRanges(ProPosition):
    """``ranges`` appended to ``positionAddress`` and funded."""

    positionAddress: str
    ranges: tuple[ProRange, ...]
    slippagePct: Decimal

    action: ClassVar[str] = "add_ranges"
    route: ClassVar[str] = "/trading/clmm/pro/add-ranges"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "positionAddress", _address(self.positionAddress, "positionAddress"))
        object.__setattr__(self, "ranges", _checked_ranges(self.ranges))
        object.__setattr__(self, "slippagePct", _amount(self.slippagePct, "slippagePct"))


@dataclass(frozen=True, kw_only=True)
class DepositProSlots(ProPosition):
    """Deposits into existing slots of ``positionAddress``."""

    positionAddress: str
    deposits: tuple[ProSlotDeposit, ...]
    slippagePct: Decimal

    action: ClassVar[str] = "deposit"
    route: ClassVar[str] = "/trading/clmm/pro/deposit"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "positionAddress", _address(self.positionAddress, "positionAddress"))
        _slots([d.slot for d in self.deposits])
        object.__setattr__(self, "deposits", tuple(
            ProSlotDeposit(
                slot=d.slot,
                baseTokenAmount=_non_negative(d.baseTokenAmount, "a deposit's baseTokenAmount"),
                quoteTokenAmount=_non_negative(d.quoteTokenAmount, "a deposit's quoteTokenAmount"),
            )
            for d in self.deposits
        ))
        object.__setattr__(self, "slippagePct", _amount(self.slippagePct, "slippagePct"))


@dataclass(frozen=True, kw_only=True)
class WithdrawProSlots(ProPosition):
    """``percentage`` of the liquidity of ``slots`` of ``positionAddress`` withdrawn."""

    positionAddress: str
    slots: tuple[int, ...]
    percentage: Decimal

    action: ClassVar[str] = "withdraw"
    route: ClassVar[str] = "/trading/clmm/pro/withdraw"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "positionAddress", _address(self.positionAddress, "positionAddress"))
        object.__setattr__(self, "slots", _slots(self.slots))
        pct = _amount(self.percentage, "percentage")
        if pct > 100:
            raise IntentError(f"percentage is at most 100, not {pct}")
        object.__setattr__(self, "percentage", pct)


@dataclass(frozen=True, kw_only=True)
class RemoveProRanges(ProPosition):
    """``slots`` of ``positionAddress`` emptied (fees claimed) and deleted."""

    positionAddress: str
    slots: tuple[int, ...]

    action: ClassVar[str] = "remove_ranges"
    route: ClassVar[str] = "/trading/clmm/pro/remove-ranges"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "positionAddress", _address(self.positionAddress, "positionAddress"))
        object.__setattr__(self, "slots", _slots(self.slots))


@dataclass(frozen=True, kw_only=True)
class CollectProFees(ProPosition):
    """The fees of ``positionAddress`` claimed: to the owner, whoever signs."""

    positionAddress: str

    action: ClassVar[str] = "collect"
    route: ClassVar[str] = "/trading/clmm/pro/collect"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "positionAddress", _address(self.positionAddress, "positionAddress"))


#: The position delegate permissions, by name: what a delegate may sign.
PRO_POSITION_PERMISSIONS: Mapping[str, int] = {
    "add": 1, "remove": 2, "claim_fee": 4, "claim_reward": 8, "update_ranges": 16,
}
#: The limit-order delegate permission.
PRO_ORDER_PERMISSIONS: Mapping[str, int] = {"cancel": 1}


@dataclass(frozen=True, kw_only=True)
class SetProDelegate(ProPosition):
    """``delegate`` approved on the NFT account of ``address`` (a position, or
    a limit order with ``isOrder``) with ``permissions``; no delegate revokes.
    The owner signs."""

    address: str
    isOrder: bool = False
    delegate: Optional[str] = None
    permissions: tuple[str, ...] = ()

    action: ClassVar[str] = "set_delegate"
    route: ClassVar[str] = "/trading/clmm/pro/set-delegate"

    def _validate(self) -> None:
        self.adapter  # noqa: B018
        object.__setattr__(self, "address", _address(self.address, "address"))
        if self.delegate is not None:
            object.__setattr__(self, "delegate", _address(self.delegate, "delegate"))
            if self.delegate == self.walletAddress:
                raise IntentError("the delegate is another key than the owner's")
        elif self.permissions:
            raise IntentError("permissions are granted to a delegate: name one, or give none to revoke")
        known = PRO_ORDER_PERMISSIONS if self.isOrder else PRO_POSITION_PERMISSIONS
        unknown = [p for p in self.permissions if p not in known]
        if unknown:
            raise IntentError(f"unknown permission {unknown}: choose from {sorted(known)}")
        object.__setattr__(self, "permissions", tuple(self.permissions))

    @property
    def mask(self) -> int:
        known = PRO_ORDER_PERMISSIONS if self.isOrder else PRO_POSITION_PERMISSIONS
        return sum(known[p] for p in set(self.permissions))


#: Each LP route's intent, by its adapter's family and action.
LP_ROUTES: dict[tuple[str, str], type[Liquidity]] = {
    ("clmm", "open"): OpenClmmPosition,
    ("clmm", "add"): AddClmmLiquidity,
    ("clmm", "remove"): RemoveClmmLiquidity,
    ("clmm", "collect"): CollectClmmFees,
    ("clmm", "close"): CloseClmmPosition,
    ("amm", "open"): AddAmmLiquidity,
    ("amm", "add"): AddAmmLiquidity,
    ("amm", "remove"): RemoveAmmLiquidity,
    ("amm", "collect"): CollectAmmFees,
    ("amm", "close"): CloseAmmPosition,
}


def lp_on(venue: str, action: str, **fields: Any) -> Liquidity:
    """The LP intent of ``action`` on ``venue``, an adapter's name (a pool's
    ``kind`` as :func:`the connector` reads it). ``fields`` are
    the route's own."""
    for family, table in (("clmm", CLMM_CONNECTORS), ("amm", AMM_CONNECTORS)):
        for connector, adapter in table.items():
            if adapter == venue:
                if (family, action) not in LP_ROUTES:
                    break
                return made(
                    LP_ROUTES[(family, action)], {"connector": connector, **fields}
                )
    raise IntentError(f"{venue!r} has no LP {action}")
