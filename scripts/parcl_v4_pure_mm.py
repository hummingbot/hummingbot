import logging
import os
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from pydantic import Field

from hummingbot.connector.connector_base import ConnectorBase
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_utils import (
    clamp_price_to_band,
    is_oracle_healthy,
    unscale_price,
)
from hummingbot.core.data_type.common import MarketDict, OrderType, PositionAction, PriceType, TradeType
from hummingbot.core.data_type.order_candidate import PerpetualOrderCandidate
from hummingbot.core.event.events import OrderFilledEvent
from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase


class ParclV4PureMMConfig(StrategyV2ConfigBase):
    """
    Configuration for passive two-sided quoting with inventory skew on Parcl V4
    Real Estate perpetual markets.
    """

    script_file_name: str = os.path.basename(__file__)
    controllers_config: List[str] = []
    exchange: str = Field(
        default="parcl_v4_perpetual_testnet",
        description="Connector name ('parcl_v4_perpetual' for mainnet or 'parcl_v4_perpetual_testnet' for devnet)",
    )
    trading_pair: str = Field(
        default="NYC-USDC",
        description="Parcl V4 perpetual market pair (e.g. NYC-USDC, MIAMI-USDC)",
    )
    order_amount: Decimal = Field(
        default=Decimal("0.25"),
        gt=Decimal("0"),
        description="Quote size per side in contract units (e.g. 0.25 sq ft)",
    )
    bid_spread: Decimal = Field(
        default=Decimal("0.0040"),
        gt=Decimal("0"),
        description="Base bid half-spread from reference price (0.0040 = 40 bps)",
    )
    ask_spread: Decimal = Field(
        default=Decimal("0.0040"),
        gt=Decimal("0"),
        description="Base ask half-spread from reference price (0.0040 = 40 bps)",
    )
    order_refresh_time: int = Field(
        default=30,
        ge=5,
        description="Seconds between quote refreshes",
    )
    max_position_size: Decimal = Field(
        default=Decimal("2.0"),
        gt=Decimal("0"),
        description="Hard inventory cap in contract units; stops opening on the heavy side",
    )
    inventory_skew_bps: Decimal = Field(
        default=Decimal("50"),
        ge=Decimal("0"),
        description="Maximum reservation-price shift in bps at full inventory saturation",
    )
    oracle_weight: Decimal = Field(
        default=Decimal("0.60"),
        ge=Decimal("0"),
        le=Decimal("1"),
        description="Weight on Parcl daily oracle price vs orderbook mid price (0..1)",
    )
    leverage: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Target leverage applied to new opening orders",
    )
    post_only: bool = Field(
        default=True,
        description="Submit passive LIMIT_MAKER quotes to capture maker fee rebates",
    )

    def update_markets(self, markets: MarketDict) -> MarketDict:
        markets[self.exchange] = markets.get(self.exchange, set()) | {self.trading_pair}
        return markets


class ParclV4PureMM(StrategyV2Base):
    """
    Passive two-sided market-making strategy tailored for Parcl V4 Real Estate
    perpetuals.

    Key design features for Parcl V4:
    1. **Oracle/Mid Blend Reference**: Anchors fair value to a configurable blend
       of the Parcl Labs daily oracle price and live CLOB mid price.
    2. **Linear Inventory Skew**: Shifts the reservation price downward when net
       long and upward when net short so inventory naturally mean-reverts.
    3. **Fail-Closed Oracle Guard**: Halts new opening quotes if `oracleStatus`
       is Stale or Halted, while still allowing reduce-only quotes on the
       risk-reducing side when the oracle is merely Stale.
    4. **Price Band Clamping & Post-Only Execution**: Clamps quotes strictly
       inside the market's `priceBandBps` around oracle and submits `LIMIT_MAKER`
       (`post_only: true`) orders.
    """

    def __init__(self, connectors: Dict[str, ConnectorBase], config: ParclV4PureMMConfig) -> None:
        super().__init__(connectors, config)
        self.config = config
        self._create_timestamp: float = 0.0
        self._leverage_initialized: bool = False

    def _connector(self) -> ConnectorBase:
        return self.connectors[self.config.exchange]

    def _net_position_amount(self) -> Decimal:
        """Return signed net position size (+long / -short) for the configured trading pair."""
        connector = self._connector()
        net = Decimal("0")
        for pos in connector.account_positions.values():
            if pos.trading_pair == self.config.trading_pair:
                net += pos.amount
        return net

    def _active_open_order_amounts(self) -> Tuple[Decimal, Decimal]:
        """
        Return `(open_buy_qty, open_sell_qty)` for active orders on the configured
        trading pair, accounting for any partial fills.
        """
        open_buy = Decimal("0")
        open_sell = Decimal("0")
        for order in self.get_active_orders(connector_name=self.config.exchange):
            if order.trading_pair != self.config.trading_pair:
                continue
            qty = Decimal(str(order.quantity))
            filled = getattr(order, "filled_quantity", None)
            if filled is not None:
                filled_dec = Decimal(str(filled))
                if not filled_dec.is_nan() and filled_dec > Decimal("0"):
                    qty = max(Decimal("0"), qty - filled_dec)
            if qty <= Decimal("0"):
                continue
            if order.is_buy:
                open_buy += qty
            else:
                open_sell += qty
        return open_buy, open_sell

    def _min_order_size(self) -> Decimal:
        """Return the market's minimum order size if trading rules are loaded."""
        connector = self._connector()
        trading_rules = getattr(connector, "trading_rules", None)
        if isinstance(trading_rules, dict):
            rule = trading_rules.get(self.config.trading_pair)
            if rule is not None and getattr(rule, "min_order_size", None) is not None:
                return Decimal(str(rule.min_order_size))
        return Decimal("0")

    def _compute_reference_price(self) -> Optional[Decimal]:
        """Blend Parcl V4 oracle price with CLOB mid price."""
        connector = self._connector()
        market_info = connector.get_cached_market_info(self.config.trading_pair) if hasattr(connector, "get_cached_market_info") else None
        oracle_price = (
            unscale_price(market_info["oraclePrice"])
            if market_info and market_info.get("oraclePrice")
            else Decimal("0")
        )
        mid_price = connector.get_price_by_type(self.config.trading_pair, PriceType.MidPrice)
        if mid_price is None or mid_price.is_nan() or mid_price <= Decimal("0"):
            return oracle_price if oracle_price > Decimal("0") else None
        if oracle_price <= Decimal("0"):
            return mid_price

        w = self.config.oracle_weight
        return (w * oracle_price) + ((Decimal("1") - w) * mid_price)

    def _compute_skewed_quotes(
        self,
        reference_price: Decimal,
        net_position: Decimal,
    ) -> Dict[TradeType, Decimal]:
        """
        Compute bid and ask quote prices with linear inventory skew and
        protocol price-band clamping.
        """
        inv_ratio = max(
            Decimal("-1"),
            min(Decimal("1"), net_position / self.config.max_position_size),
        )
        skew_frac = inv_ratio * (self.config.inventory_skew_bps / Decimal("10000"))
        reservation_price = reference_price * (Decimal("1") - skew_frac)

        raw_bid = reservation_price * (Decimal("1") - self.config.bid_spread)
        raw_ask = reservation_price * (Decimal("1") + self.config.ask_spread)

        connector = self._connector()
        market_info = connector.get_cached_market_info(self.config.trading_pair) if hasattr(connector, "get_cached_market_info") else None
        if market_info:
            oracle_price = unscale_price(market_info.get("oraclePrice", "0"))
            band_bps = int(market_info.get("priceBandBps", 0))
            tick_size = unscale_price(market_info.get("tickSize", "1000000"))
            if oracle_price > Decimal("0") and band_bps > 0:
                raw_bid = clamp_price_to_band(raw_bid, oracle_price, band_bps, tick_size=tick_size)
                raw_ask = clamp_price_to_band(raw_ask, oracle_price, band_bps, tick_size=tick_size)

        bid_price = connector.quantize_order_price(self.config.trading_pair, raw_bid)
        ask_price = connector.quantize_order_price(self.config.trading_pair, raw_ask)
        return {TradeType.BUY: bid_price, TradeType.SELL: ask_price}

    def on_tick(self) -> None:
        if not self._leverage_initialized:
            self._connector().set_leverage(self.config.trading_pair, self.config.leverage)
            self._leverage_initialized = True

        if self._create_timestamp > self.current_timestamp:
            return

        self.cancel_all_orders()
        proposals = self.create_proposal()
        if proposals:
            adjusted = self.adjust_proposal_to_budget(proposals)
            self.place_orders(adjusted)
        self._create_timestamp = self.current_timestamp + self.config.order_refresh_time

    def create_proposal(self) -> List[PerpetualOrderCandidate]:
        connector = self._connector()
        market_info = connector.get_cached_market_info(self.config.trading_pair) if hasattr(connector, "get_cached_market_info") else None
        oracle_ok, oracle_reason = is_oracle_healthy(market_info)

        reference_price = self._compute_reference_price()
        if reference_price is None or reference_price <= Decimal("0"):
            self.logger().warning(f"No valid reference price for {self.config.trading_pair}; skipping cycle.")
            return []

        net_position = self._net_position_amount()
        open_buy, open_sell = self._active_open_order_amounts()
        min_order_size = self._min_order_size()
        quotes = self._compute_skewed_quotes(reference_price, net_position)
        order_type = OrderType.LIMIT_MAKER if self.config.post_only else OrderType.LIMIT
        candidates: List[PerpetualOrderCandidate] = []

        # Bid side (BUY): reduces exposure if net short; opens/adds if flat or long
        bid_reduces = net_position < Decimal("0")
        if bid_reduces:
            remaining_reduce = max(Decimal("0"), abs(net_position) - open_buy)
            raw_bid_size = min(self.config.order_amount, remaining_reduce)
        elif oracle_ok:
            effective_long_exposure = net_position + open_buy
            remaining_long_capacity = max(Decimal("0"), self.config.max_position_size - effective_long_exposure)
            raw_bid_size = min(self.config.order_amount, remaining_long_capacity)
        else:
            raw_bid_size = Decimal("0")

        bid_amount = (
            connector.quantize_order_amount(self.config.trading_pair, raw_bid_size)
            if raw_bid_size > Decimal("0")
            else Decimal("0")
        )
        if bid_amount > Decimal("0") and bid_amount >= min_order_size:
            candidates.append(
                PerpetualOrderCandidate(
                    trading_pair=self.config.trading_pair,
                    is_maker=self.config.post_only,
                    order_type=order_type,
                    order_side=TradeType.BUY,
                    amount=bid_amount,
                    price=quotes[TradeType.BUY],
                    leverage=Decimal(self.config.leverage),
                )
            )

        # Ask side (SELL): reduces exposure if net long; opens/adds if flat or short
        ask_reduces = net_position > Decimal("0")
        if ask_reduces:
            remaining_reduce = max(Decimal("0"), net_position - open_sell)
            raw_ask_size = min(self.config.order_amount, remaining_reduce)
        elif oracle_ok:
            effective_short_exposure = abs(net_position) + open_sell
            remaining_short_capacity = max(Decimal("0"), self.config.max_position_size - effective_short_exposure)
            raw_ask_size = min(self.config.order_amount, remaining_short_capacity)
        else:
            raw_ask_size = Decimal("0")

        ask_amount = (
            connector.quantize_order_amount(self.config.trading_pair, raw_ask_size)
            if raw_ask_size > Decimal("0")
            else Decimal("0")
        )
        if ask_amount > Decimal("0") and ask_amount >= min_order_size:
            candidates.append(
                PerpetualOrderCandidate(
                    trading_pair=self.config.trading_pair,
                    is_maker=self.config.post_only,
                    order_type=order_type,
                    order_side=TradeType.SELL,
                    amount=ask_amount,
                    price=quotes[TradeType.SELL],
                    leverage=Decimal(self.config.leverage),
                )
            )

        if not oracle_ok:
            self.logger().warning(
                f"Parcl V4 oracle unhealthy ({oracle_reason}); suppressing opening quotes "
                f"(reduce-only quotes={len(candidates)})."
            )
        return candidates

    def adjust_proposal_to_budget(
        self,
        proposal: List[PerpetualOrderCandidate],
    ) -> List[PerpetualOrderCandidate]:
        return self._connector().budget_checker.adjust_candidates(proposal, all_or_none=False)

    def place_orders(self, proposal: List[PerpetualOrderCandidate]) -> None:
        net_position = self._net_position_amount()
        for order in proposal:
            if order.amount <= Decimal("0"):
                continue
            is_closing = (
                (order.order_side == TradeType.BUY and net_position < Decimal("0"))
                or (order.order_side == TradeType.SELL and net_position > Decimal("0"))
            )
            position_action = PositionAction.CLOSE if is_closing else PositionAction.OPEN
            if order.order_side == TradeType.BUY:
                self.buy(
                    connector_name=self.config.exchange,
                    trading_pair=order.trading_pair,
                    amount=order.amount,
                    order_type=order.order_type,
                    price=order.price,
                    position_action=position_action,
                )
            else:
                self.sell(
                    connector_name=self.config.exchange,
                    trading_pair=order.trading_pair,
                    amount=order.amount,
                    order_type=order.order_type,
                    price=order.price,
                    position_action=position_action,
                )

    def cancel_all_orders(self) -> None:
        for order in self.get_active_orders(connector_name=self.config.exchange):
            self.cancel(self.config.exchange, order.trading_pair, order.client_order_id)

    def did_fill_order(self, event: OrderFilledEvent) -> None:
        msg = (
            f"{event.trade_type.name} {round(event.amount, 4)} {event.trading_pair} "
            f"@ {round(event.price, 2)} USDC on {self.config.exchange}"
        )
        self.log_with_clock(logging.INFO, msg)
        self.notify_hb_app_with_timestamp(msg)

    def format_status(self) -> str:
        connector = self._connector()
        net_pos = self._net_position_amount()
        ref = self._compute_reference_price()
        market_info = connector.get_cached_market_info(self.config.trading_pair) if hasattr(connector, "get_cached_market_info") else None
        oracle_status = market_info.get("oracleStatus", "Unknown") if market_info else "Unknown"
        oracle_px = unscale_price(market_info["oraclePrice"]) if market_info and market_info.get("oraclePrice") else Decimal("0")
        lines = [
            f"Parcl V4 Pure MM | {self.config.exchange} | {self.config.trading_pair}",
            f"  Oracle: ${oracle_px:.2f} ({oracle_status}) | Reference: ${ref:.2f}" if ref else f"  Oracle: ${oracle_px:.2f} ({oracle_status})",
            f"  Net Position: {net_pos:+.4f} / ±{self.config.max_position_size:.4f} | Active Orders: {len(self.get_active_orders(self.config.exchange))}",
        ]
        return "\n".join(lines)
