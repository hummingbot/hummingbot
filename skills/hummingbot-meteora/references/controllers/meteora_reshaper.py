"""Meteora Reshaper: a sample controller shipped in the hummingbot-meteora skill.

Install it by copying this file to ``controllers/generic/meteora_reshaper.py``
(``skills/hummingbot-meteora/scripts/install_controller.py meteora_reshaper``).

It runs one Meteora DLMM position and keeps reshaping it around the price. It is
inspired by HawkFi's Precision Hybrid model, in its "Precision Hybrid + Rebalance"
variant (https://hawkfi.gitbook.io/whitepaper/hawkfi-solana/hawkfi-models/precision-hybrid):
the shape, the triggers and the defaults follow HawkFi's published description. It is an
independent implementation on Hummingbot's connector and is not affiliated with HawkFi.
Three parts:

- **Hybrid shape.** Liquidity is deposited half as Spot (even across the range, for fees
  near the price) and half as Bid-Ask (weighted to the edges, for swings). The share is
  ``spot_share_pct``.
- **Reshape.** While the price stays inside the range, the range does not move. Once the
  active bin has moved ``reshape_bins`` (34) from where the shape was last centred, all
  liquidity is taken out and put back in the same range, re-centred on the price. With
  ``auto_compound`` the fees earned are collected and put back in with it.
- **Swapless rebalance, "ping pong".** When the price leaves the range, the position is
  closed and a new one is opened right next to the price with the token it came out
  holding, and nothing is swapped: after a fall it holds base, which goes into
  ``bins_if_down`` (68) bins above the price; after a rise it holds quote, which goes
  into ``bins_if_up`` (68) bins below it. ``spread_bins`` (0) is the gap from the price.

``dry_run`` is true by default: the controller reads the pool, logs every open, reshape
and rebalance it would make, follows a pretend position so the triggers can be watched
over time, and sends nothing.

What to know before running it live:

- It calls the Solana client directly, because reshaping needs "remove" and "add" on an
  open position and no executor does that. Its trades do not appear in ``history`` or
  ``lphistory``; this controller's log and ``status`` are the record.
- The position is remembered in memory. After a restart, set ``position_address`` to
  the position it left and it takes that over; otherwise it opens a second one.
- Stopping the bot does not close the position. Set ``close_position: true`` and wait
  for the close before stopping.
- Every reshape is three transactions and every rebalance at least three. With the
  defaults (34 bins, no cooldown, move at the first bin out of range) a trending market
  rebalances at every bin. Raise ``out_of_range_bins`` or ``rebalance_cooldown`` to
  trade less.
- A swapless rebalance leaves the position on one side of the price: it earns nothing
  until the price comes back into the new range.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from hummingbot.connector.gateway.solana.connectors.meteora_clmm.meteora_clmm_adapter import MAX_OPEN_BINS
from hummingbot.core.data_type.common import MarketDict
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction

DEX, TRADING_TYPE = "meteora", "clmm"
SPOT, BID_ASK = 0, 2
TX_CONFIRMED = 1
ZERO = Decimal("0")


class MeteoraReshaperConfig(ControllerConfigBase):
    controller_name: str = "meteora_reshaper"
    connector_name: str = Field(default="solana-mainnet-beta")
    trading_pair: str
    pool_address: str

    # What the first position is opened with. Both tokens: a range centred on the price.
    # Base only: a range above the price. Quote only: a range below it.
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    # Take over this position instead of opening one (after a restart).
    position_address: Optional[str] = Field(default=None)

    # Shape: the share of each deposit placed as Spot; the rest is Bid-Ask.
    spot_share_pct: Decimal = Field(default=Decimal("50"), ge=0, le=100)
    # Width of the first position, in bins.
    range_bins: int = Field(default=68, ge=2)

    # Reshape inside the range once the active bin is this many bins from the shape's centre.
    reshape_bins: int = Field(default=34, ge=1, json_schema_extra={"is_updatable": True})
    auto_compound: bool = Field(default=True, json_schema_extra={"is_updatable": True})

    # Swapless rebalance of the whole range: "both", "up", "down" or "none".
    rebalance_direction: str = Field(default="both", json_schema_extra={"is_updatable": True})
    bins_if_down: int = Field(default=68, ge=1)
    bins_if_up: int = Field(default=68, ge=1)
    spread_bins: int = Field(default=0, ge=0, json_schema_extra={"is_updatable": True})
    # How many bins outside the range the price must be before the range moves.
    out_of_range_bins: int = Field(default=1, ge=1, json_schema_extra={"is_updatable": True})
    # Seconds after a rebalance before the next one.
    rebalance_cooldown: float = Field(default=0.0, ge=0, json_schema_extra={"is_updatable": True})

    slippage_pct: Decimal = Field(default=Decimal("1"), gt=0, json_schema_extra={"is_updatable": True})
    # Seconds between reads of the pool.
    refresh_interval: float = Field(default=10.0, gt=0)
    # Close the position and do nothing more.
    close_position: bool = Field(default=False, json_schema_extra={"is_updatable": True})
    # True logs what would be done and sends nothing.
    dry_run: bool = Field(default=True)

    @model_validator(mode="after")
    def validate_settings(self):
        for name in ("range_bins", "bins_if_down", "bins_if_up"):
            if getattr(self, name) > MAX_OPEN_BINS:
                raise ValueError(f"{name} is {getattr(self, name)}: a Meteora DLMM open is at most {MAX_OPEN_BINS} bins")
        if self.rebalance_direction not in ("both", "up", "down", "none"):
            raise ValueError(f"rebalance_direction {self.rebalance_direction!r} is not both, up, down or none")
        if self.position_address is None and self.base_amount == 0 and self.quote_amount == 0:
            raise ValueError("set base_amount and/or quote_amount to open a position, or position_address to take one over")
        return self

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


def first_range(active: int, bins: int, base: Decimal, quote: Decimal, spread: int) -> tuple[int, int]:
    """The first position's bins for what it is funded with: centred on the active bin
    with both tokens, above it with base only, below it with quote only."""
    if base > 0 and quote > 0:
        lower = active - bins // 2
        return lower, lower + bins - 1
    if base > 0:
        return range_above(active, bins, spread)
    return range_below(active, bins, spread)


def range_above(active: int, bins: int, spread: int) -> tuple[int, int]:
    """``bins`` bins of base only, starting ``spread`` bins above the active bin."""
    return active + 1 + spread, active + spread + bins


def range_below(active: int, bins: int, spread: int) -> tuple[int, int]:
    """``bins`` bins of quote only, ending ``spread`` bins below the active bin."""
    return active - spread - bins + 1, active - spread


def rebalance_side(active: int, lower: int, upper: int, out_of_range_bins: int, direction: str) -> Optional[str]:
    """"down" or "up" when the price is far enough outside ``[lower, upper]`` to move
    the range and ``direction`` allows it, else None. A base-only range opened right
    above the price starts one bin away from it, so the gap below counts from there."""
    if lower - 1 - active >= out_of_range_bins and direction in ("both", "down"):
        return "down"
    if active - upper >= out_of_range_bins and direction in ("both", "up"):
        return "up"
    return None


def should_reshape(active: int, lower: int, upper: int, centre: int, reshape_bins: int) -> bool:
    """Whether the active bin, still inside the range, is far enough from the shape's centre."""
    return lower <= active <= upper and abs(active - centre) >= reshape_bins


class MeteoraReshaper(ControllerBase):
    def __init__(self, config: MeteoraReshaperConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        #: The open position: address, lower and upper bin, and the shape's centre bin.
        self.position: Optional[Dict[str, Any]] = None
        #: Tokens this strategy holds outside the position, waiting to be deposited.
        self.capital: Dict[str, Decimal] = {"base": config.base_amount, "quote": config.quote_amount}
        #: The side the next open is on after a rebalance: "base" above the price or "quote" below it.
        self.next_side: Optional[str] = None
        self.journal: List[str] = []
        self.done = False
        self._adopted = False
        self._read_at = 0.0
        self._rebalanced_at = 0.0
        self._busy = False

    # --- the chain, through the connector's own client -------------------------------

    @property
    def connector(self):
        return self.market_data_provider.connectors[self.config.connector_name]

    @property
    def client(self):
        return self.connector._get_gateway_instance()

    def _note(self, line: str) -> None:
        self.logger().info(line)
        self.journal = [*self.journal[-19:], line]

    @staticmethod
    def _landed(answer: Dict[str, Any], what: str) -> Dict[str, Any]:
        if answer.get("status") != TX_CONFIRMED:
            raise RuntimeError(f"{what} did not confirm: {answer}")
        return answer["data"]

    def _take(self, base: Any, quote: Any) -> None:
        """Tokens that came out of the position: back into the strategy's capital."""
        self.capital["base"] += Decimal(str(base))
        self.capital["quote"] += Decimal(str(quote))

    def _spend(self, data: Dict[str, Any]) -> None:
        """Tokens a deposit took: out of the strategy's capital."""
        for side, key in (("base", "baseTokenAmountAdded"), ("quote", "quoteTokenAmountAdded")):
            self.capital[side] = max(ZERO, self.capital[side] - Decimal(str(data[key])))

    def _shares(self, amount: Decimal) -> tuple[Decimal, Decimal]:
        spot = amount * self.config.spot_share_pct / 100
        return spot, amount - spot

    # --- actions ---------------------------------------------------------------------

    async def _open(self, active: int) -> None:
        """Open the position with the Spot share of what its side takes; the Bid-Ask
        share follows as a deposit."""
        config = self.config
        if self.next_side == "base":
            lower, upper = range_above(active, config.bins_if_down, config.spread_bins)
            base, quote = self.capital["base"], ZERO
        elif self.next_side == "quote":
            lower, upper = range_below(active, config.bins_if_up, config.spread_bins)
            base, quote = ZERO, self.capital["quote"]
        else:
            base, quote = self.capital["base"], self.capital["quote"]
            lower, upper = first_range(active, config.range_bins, base, quote, config.spread_bins)
            if quote == 0:
                self.next_side = "base"
            elif base == 0:
                self.next_side = "quote"
        if base == 0 and quote == 0 and not config.dry_run:
            raise RuntimeError(f"nothing to open a position with: the strategy holds {self.capital}")
        self._note(
            f"{'DRY RUN would open' if config.dry_run else 'Opening'} bins {lower} to {upper} around active bin "
            f"{active} with {base} base and {quote} quote, {config.spot_share_pct}% Spot and the rest Bid-Ask"
        )
        if config.dry_run:
            self.position = {"address": "dry-run", "lower": lower, "upper": upper, "centre": active}
            return
        spot_base, _ = self._shares(base)
        spot_quote, _ = self._shares(quote)
        strategy = SPOT if config.spot_share_pct > 0 else BID_ASK
        if config.spot_share_pct == 0:
            spot_base, spot_quote = base, quote
        data = self._landed(await self.client.clmm_open_position(
            network=self.connector.network,
            wallet_address=self.connector.address,
            pool_address=config.pool_address,
            lower_price=None,
            upper_price=None,
            dex=DEX,
            trading_type=TRADING_TYPE,
            base_token_amount=float(spot_base),
            quote_token_amount=float(spot_quote),
            slippage_pct=float(config.slippage_pct),
            extra_params={"lower_index": lower, "upper_index": upper, "strategyType": strategy},
        ), "open")
        self._spend(data)
        self.position = {"address": data["positionAddress"], "lower": lower, "upper": upper, "centre": active}
        self._note(f"Opened position {data['positionAddress']}")
        if config.spot_share_pct < 100:
            await self._add(BID_ASK, base - spot_base, quote - spot_quote)

    async def _add(self, strategy: int, base: Decimal, quote: Decimal) -> None:
        if base <= 0 and quote <= 0:
            return
        data = self._landed(await self.client.clmm_add_liquidity(
            network=self.connector.network,
            wallet_address=self.connector.address,
            position_address=self.position["address"],
            dex=DEX,
            trading_type=TRADING_TYPE,
            base_token_amount=float(base),
            quote_token_amount=float(quote),
            slippage_pct=float(self.config.slippage_pct),
            extra_params={"strategyType": strategy},
        ), "deposit")
        self._spend(data)

    async def _deposit(self, active: int) -> None:
        """Put the strategy's idle tokens into the position in the hybrid shape. Base
        goes into bins above the active one and quote into bins up to it, so a token
        whose side of the range the price has passed stays idle."""
        base = self.capital["base"] if active < self.position["upper"] else ZERO
        quote = self.capital["quote"] if active >= self.position["lower"] else ZERO
        if base <= 0 and quote <= 0:
            return
        spot_base, bid_ask_base = self._shares(base)
        spot_quote, bid_ask_quote = self._shares(quote)
        await self._add(SPOT, spot_base, spot_quote)
        await self._add(BID_ASK, bid_ask_base, bid_ask_quote)

    async def _reshape(self, active: int) -> None:
        position = self.position
        self._note(
            f"{'DRY RUN would reshape' if self.config.dry_run else 'Reshaping'} bins {position['lower']} to "
            f"{position['upper']}: active bin {active} is {abs(active - position['centre'])} bins from the "
            f"shape's centre {position['centre']}"
        )
        if self.config.dry_run:
            position["centre"] = active
            return
        common = dict(
            network=self.connector.network, wallet_address=self.connector.address,
            position_address=position["address"], dex=DEX, trading_type=TRADING_TYPE,
        )
        removed = self._landed(await self.client.clmm_remove_liquidity(percentage=100, **common), "remove")
        self._take(removed["baseTokenAmountRemoved"], removed["quoteTokenAmountRemoved"])
        position["centre"] = active
        if self.config.auto_compound:
            fees = self._landed(await self.client.clmm_collect_fees(**common), "fee collection")
            self._take(fees["baseFeeAmountCollected"], fees["quoteFeeAmountCollected"])
        await self._deposit(active)

    async def _close(self, why: str) -> None:
        position = self.position
        self._note(f"{'DRY RUN would close' if self.config.dry_run else 'Closing'} position {position['address']}: {why}")
        if not self.config.dry_run:
            data = self._landed(await self.client.clmm_close_position(
                network=self.connector.network,
                wallet_address=self.connector.address,
                position_address=position["address"],
                dex=DEX,
                trading_type=TRADING_TYPE,
                slippage_pct=float(self.config.slippage_pct),
            ), "close")
            self._take(
                data["baseTokenAmountRemoved"] + data["baseFeeAmountCollected"],
                data["quoteTokenAmountRemoved"] + data["quoteFeeAmountCollected"],
            )
        self.position = None

    async def _adopt(self, active: int) -> None:
        info = await self.client.clmm_position_info(
            network=self.connector.network, position_address=self.config.position_address, dex=DEX,
            trading_type=TRADING_TYPE,
        )
        if info["poolAddress"] != self.config.pool_address:
            raise RuntimeError(f"position {self.config.position_address} is in pool {info['poolAddress']}")
        self.position = {
            "address": self.config.position_address, "lower": info["lowerBinId"], "upper": info["upperBinId"],
            "centre": active,
        }
        self._note(f"Took over position {self.config.position_address}, bins {info['lowerBinId']} to {info['upperBinId']}")

    # --- one pass --------------------------------------------------------------------

    async def _work(self) -> None:
        now = self.market_data_provider.time()
        if self.done or now - self._read_at < self.config.refresh_interval:
            return
        self._read_at = now
        config = self.config
        pool = await self.client.pool_info(
            network=self.connector.network, pool_address=config.pool_address, dex=DEX, trading_type=TRADING_TYPE
        )
        active = pool["activeBinId"]
        self.processed_data.update({"active_bin": active, "price": pool["price"], "bin_step": pool["binStep"]})

        if config.position_address is not None and not self._adopted:
            await self._adopt(active)
            self._adopted = True
        if config.close_position:
            if self.position is not None:
                await self._close("close_position is set")
            self.done = True
            self._note(f"Stopped. The strategy holds {self.capital['base']} base and {self.capital['quote']} quote")
            return
        if self.position is None:
            await self._open(active)
            return

        lower, upper = self.position["lower"], self.position["upper"]
        side = rebalance_side(active, lower, upper, config.out_of_range_bins, config.rebalance_direction)
        if side is not None and now - self._rebalanced_at >= config.rebalance_cooldown:
            await self._close(f"active bin {active} is {side} out of bins {lower} to {upper}")
            self.next_side = "base" if side == "down" else "quote"
            self._rebalanced_at = now
            await self._open(active)
        elif should_reshape(active, lower, upper, self.position["centre"], config.reshape_bins):
            await self._reshape(active)
        elif not config.dry_run:
            await self._deposit(active)

    async def _guarded_work(self) -> None:
        try:
            await self._work()
        except Exception as error:
            self.logger().error(f"Meteora reshaper pass failed: {error}", exc_info=True)
        finally:
            self._busy = False

    async def update_processed_data(self):
        # A pass sends transactions and waits for them, so it runs beside the control
        # loop, one at a time.
        if not self._busy:
            self._busy = True
            safe_ensure_future(self._guarded_work())

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    def on_stop(self):
        if self.position is not None and not self.config.dry_run:
            self.logger().warning(
                f"Stopped with position {self.position['address']} left open: it is not closed on stop. "
                "Set position_address to it to take it over on the next start"
            )

    def to_format_status(self) -> List[str]:
        mode = "DRY RUN, nothing is sent" if self.config.dry_run else "LIVE"
        lines = [f"Meteora reshaper on {self.config.trading_pair} ({mode}): pool {self.config.pool_address}"]
        if "active_bin" in self.processed_data:
            data = self.processed_data
            lines.append(f"  Price {data['price']}, active bin {data['active_bin']}, bin step {data['bin_step']}")
        if self.position is not None:
            position = self.position
            lines.append(
                f"  Position {position['address']}: bins {position['lower']} to {position['upper']}, "
                f"shape centred on bin {position['centre']}"
            )
        lines.append(f"  Idle: {self.capital['base']} base, {self.capital['quote']} quote")
        lines.extend(f"  {line}" for line in self.journal[-6:])
        return lines
