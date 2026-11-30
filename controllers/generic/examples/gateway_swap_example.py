"""One swap on Solana, placed on the connector itself (no executor).

The controller prices the swap on the connector, places it with ``connector.buy`` or
``connector.sell``, and follows it through the connector's order events.

With no ``swap_provider`` the price is the first router's of the client config's
``solana_swap_providers`` and the swap goes to whichever of them quotes it best. Naming one
(a router such as ``dflow`` or a pool connector such as ``orca_clmm``) prices and
swaps on that venue alone.
"""
from decimal import Decimal
from typing import List, Optional

from pydantic import Field

from hummingbot.core.data_type.common import MarketDict, OrderType, TradeType
from hummingbot.core.event.event_forwarder import SourceInfoEventForwarder
from hummingbot.core.event.events import MarketEvent, MarketOrderFailureEvent, OrderFilledEvent
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction


class GatewaySwapExampleConfig(ControllerConfigBase):
    controller_name: str = "examples.gateway_swap_example"
    connector_name: str = Field(default="solana-mainnet-beta")
    trading_pair: str = Field(default="SOL-USDC")
    side: TradeType = Field(default=TradeType.SELL)
    amount: Decimal = Field(default=Decimal("0.01"))  # in base token
    # The one connector to price and swap on; the configured routers when it is not set.
    swap_provider: Optional[str] = Field(default=None)
    slippage_pct: Decimal = Field(default=Decimal("1"))

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


class GatewaySwapExample(ControllerBase):
    def __init__(self, config: GatewaySwapExampleConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.quoted_price: Optional[Decimal] = None
        self.order_id: Optional[str] = None
        self.fill: Optional[OrderFilledEvent] = None
        self.failure: Optional[str] = None
        self._fill_forwarder = SourceInfoEventForwarder(self._on_fill)
        self._failure_forwarder = SourceInfoEventForwarder(self._on_failure)

    @property
    def connector(self):
        return self.market_data_provider.connectors[self.config.connector_name]

    async def on_start(self):
        self.connector.add_listener(MarketEvent.OrderFilled, self._fill_forwarder)
        self.connector.add_listener(MarketEvent.OrderFailure, self._failure_forwarder)

    def on_stop(self):
        self.connector.remove_listener(MarketEvent.OrderFilled, self._fill_forwarder)
        self.connector.remove_listener(MarketEvent.OrderFailure, self._failure_forwarder)

    async def update_processed_data(self):
        if self.order_id is not None:
            return
        is_buy = self.config.side == TradeType.BUY
        self.quoted_price = await self.connector.get_quote_price(
            self.config.trading_pair, is_buy, self.config.amount, swap_provider=self.config.swap_provider
        )
        if self.quoted_price is None:
            raise ValueError(f"No price for {self.config.side.name} {self.config.amount} {self.config.trading_pair}")
        place = self.connector.buy if is_buy else self.connector.sell
        self.order_id = place(
            self.config.trading_pair,
            self.config.amount,
            OrderType.MARKET,
            self.quoted_price,
            swap_provider=self.config.swap_provider,
            slippage_pct=self.config.slippage_pct,
        )
        self.logger().info(
            f"Placed {self.config.side.name} {self.config.amount} {self.config.trading_pair} "
            f"at about {self.quoted_price} as {self.order_id}"
        )

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    def _on_fill(self, _event_tag: int, _market, event: OrderFilledEvent):
        if event.order_id == self.order_id:
            self.fill = event
            self.logger().info(
                f"Swap {self.order_id} filled on {self.connector.swap_provider_of(self.order_id)}: "
                f"{event.amount} at {event.price} (tx {event.exchange_trade_id})"
            )

    def _on_failure(self, _event_tag: int, _market, event: MarketOrderFailureEvent):
        if event.order_id == self.order_id:
            self.failure = event.error_message or "failed"
            self.logger().error(f"Swap {self.order_id} failed: {self.failure}")

    def to_format_status(self) -> List[str]:
        lines = [
            f"Gateway swap: {self.config.side.name} {self.config.amount} {self.config.trading_pair} "
            f"on {self.config.swap_provider or 'the configured routers'}"
        ]
        if self.order_id is None:
            lines.append("Waiting to place the swap")
        elif self.fill is not None:
            lines.append(
                f"Filled on {self.connector.swap_provider_of(self.order_id)}: {self.fill.amount} at "
                f"{self.fill.price} (quoted {self.quoted_price})"
            )
        elif self.failure is not None:
            lines.append(f"Failed: {self.failure}")
        else:
            lines.append(f"Order {self.order_id} sent at about {self.quoted_price}, waiting for its fill")
        return lines
