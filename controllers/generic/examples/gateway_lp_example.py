"""One concentrated liquidity position on Solana, managed on the connector itself (no executor).

The controller reads the pool on the connector, opens a position around its price with
``connector.add_liquidity``, and follows it through the connector's position cache. Opens
and closes are followed through the connector's range position events.

When to close the position is up to the user: the controller never closes it, on stop or
otherwise. Add that logic to ``_watch`` and have it call ``close_position``, which closes
with ``connector.remove_liquidity``.
"""
from decimal import Decimal
from typing import List, Optional

from pydantic import Field

from hummingbot.core.data_type.common import MarketDict
from hummingbot.core.event.event_forwarder import SourceInfoEventForwarder
from hummingbot.core.event.events import (
    MarketEvent,
    RangePositionLiquidityAddedEvent,
    RangePositionLiquidityRemovedEvent,
    RangePositionUpdateFailureEvent,
)
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.executors.gateway_utils import parse_provider
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction

WAITING, OPENING, OPEN, CLOSING, CLOSED, FAILED = "waiting", "opening", "open", "closing", "closed", "failed"


class GatewayLPExampleConfig(ControllerConfigBase):
    controller_name: str = "examples.gateway_lp_example"
    connector_name: str = Field(default="solana-mainnet-beta")
    lp_provider: str = Field(default="orca_clmm")  # a CLMM connector: orca_clmm, raydium_clmm, meteora_clmm
    trading_pair: str = Field(default="SOL-USDC")
    pool_address: str = Field(default="Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE")
    base_amount: Decimal = Field(default=Decimal("0"))
    quote_amount: Decimal = Field(default=Decimal("5"))
    # The range, as a distance from the pool's price on each side, in percent.
    lower_width_pct: Decimal = Field(default=Decimal("1"))
    upper_width_pct: Decimal = Field(default=Decimal("1"))
    slippage_pct: Decimal = Field(default=Decimal("1"))

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


class GatewayLPExample(ControllerBase):
    def __init__(self, config: GatewayLPExampleConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.dex_name, self.trading_type = parse_provider(config.lp_provider)
        self.state = WAITING
        self.order_id: Optional[str] = None
        self.position_address: Optional[str] = None
        self.opened: Optional[RangePositionLiquidityAddedEvent] = None
        self.closed: Optional[RangePositionLiquidityRemovedEvent] = None
        self._listeners = [
            (MarketEvent.RangePositionLiquidityAdded, SourceInfoEventForwarder(self._on_added)),
            (MarketEvent.RangePositionLiquidityRemoved, SourceInfoEventForwarder(self._on_removed)),
            (MarketEvent.RangePositionUpdateFailure, SourceInfoEventForwarder(self._on_failure)),
        ]

    @property
    def connector(self):
        return self.market_data_provider.connectors[self.config.connector_name]

    async def on_start(self):
        for event, forwarder in self._listeners:
            self.connector.add_listener(event, forwarder)

    def on_stop(self):
        for event, forwarder in self._listeners:
            self.connector.remove_listener(event, forwarder)
        if self.state == OPEN:
            self.logger().info(f"Stopped with position {self.position_address} on {self.config.lp_provider} left open")

    async def update_processed_data(self):
        if self.state == WAITING:
            await self._open()
        elif self.state == OPEN:
            await self._watch()

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    async def _open(self):
        pool = await self.connector.get_pool_info_by_address(
            self.config.pool_address, self.dex_name, self.trading_type
        )
        if pool is None:
            raise ValueError(f"No pool {self.config.pool_address} on {self.config.lp_provider}")
        price = Decimal(str(pool.price))
        lower_price = price * (1 - self.config.lower_width_pct / 100)
        upper_price = price * (1 + self.config.upper_width_pct / 100)
        self.state = OPENING
        self.order_id = self.connector.add_liquidity(
            trading_pair=self.config.trading_pair,
            price=float(price),
            dex_name=self.dex_name,
            trading_type=self.trading_type,
            lower_price=float(lower_price),
            upper_price=float(upper_price),
            base_token_amount=float(self.config.base_amount),
            quote_token_amount=float(self.config.quote_amount),
            pool_address=self.config.pool_address,
            slippage_pct=float(self.config.slippage_pct),
        )
        self.logger().info(
            f"Opening a position on {self.config.lp_provider} from {lower_price:.4f} to {upper_price:.4f} "
            f"(pool price {price:.4f}) as {self.order_id}"
        )

    async def _watch(self):
        position = self.connector.lp_position(self.position_address)
        if position is None:
            # Not followed yet: the first read is what makes the connector follow it.
            position = await self.connector.get_position_info_fresh(
                self.config.trading_pair, self.dex_name, self.trading_type, self.position_address
            )
        if position is None:
            raise ValueError(f"Position {self.position_address} is not on {self.config.lp_provider}")
        self.processed_data = {"position": position}
        # Decide here when to close, e.g. once position.price is outside
        # position.lower_price..position.upper_price, and call self.close_position().

    def close_position(self):
        self.state = CLOSING
        self.order_id = self.connector.remove_liquidity(
            trading_pair=self.config.trading_pair,
            dex_name=self.dex_name,
            trading_type=self.trading_type,
            position_address=self.position_address,
        )
        self.logger().info(f"Closing position {self.position_address} as {self.order_id}")

    def _on_added(self, _event_tag: int, _market, event: RangePositionLiquidityAddedEvent):
        if event.order_id == self.order_id:
            self.opened = event
            self.position_address = event.position_address
            self.state = OPEN
            self.logger().info(
                f"Position {event.position_address} opened with {event.base_amount} base and "
                f"{event.quote_amount} quote, rent {event.position_rent} (tx {event.exchange_order_id})"
            )

    def _on_removed(self, _event_tag: int, _market, event: RangePositionLiquidityRemovedEvent):
        if event.order_id == self.order_id:
            self.closed = event
            self.state = CLOSED
            self.logger().info(
                f"Position {event.position_address} closed for {event.base_amount} base and "
                f"{event.quote_amount} quote, fees {event.base_fee} base and {event.quote_fee} quote, "
                f"rent refunded {event.position_rent_refunded} (tx {event.exchange_order_id})"
            )

    def _on_failure(self, _event_tag: int, _market, event: RangePositionUpdateFailureEvent):
        if event.order_id == self.order_id:
            self.logger().error(f"Order {event.order_id} failed while {self.state}")
            # A failed close leaves the position open.
            self.state = OPEN if self.state == CLOSING else FAILED

    def to_format_status(self) -> List[str]:
        lines = [f"Gateway LP on {self.config.lp_provider} {self.config.trading_pair}: {self.state}"]
        position = self.processed_data.get("position")
        if self.state in (OPEN, CLOSING) and position is not None:
            lines.append(
                f"Position {self.position_address}: {position.base_token_amount} base, "
                f"{position.quote_token_amount} quote, range {position.lower_price:.4f} to "
                f"{position.upper_price:.4f}, price {position.price:.4f}"
            )
        if self.closed is not None:
            lines.append(
                f"Closed for {self.closed.base_amount} base and {self.closed.quote_amount} quote, "
                f"rent refunded {self.closed.position_rent_refunded}"
            )
        return lines
