"""One concentrated liquidity position on Solana, run by an LP executor that unwinds it.

The executor opens a position around the pool's price. When the controller is stopped, or
``hold_seconds`` have passed, the executor closes the position and swaps the base token it
came out with back, so that it ends as it began. That close-out swap goes to
``swap_provider`` alone when one is set (a router such as ``dflow`` or a pool
connector such as ``orca_clmm``); with none, it goes to whichever router of the client
config's ``solana_swap_providers`` quotes it best.
"""
from decimal import Decimal
from typing import List, Optional

from pydantic import Field

from hummingbot.core.data_type.common import MarketDict, TradeType
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.executors.gateway_utils import parse_provider
from hummingbot.strategy_v2.executors.lp_executor.data_types import LPExecutorConfig
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction, ExecutorAction, StopExecutorAction


class GatewayLPExecutorExampleConfig(ControllerConfigBase):
    controller_name: str = "examples.gateway_lp_executor_example"
    connector_name: str = Field(default="solana-mainnet-beta")
    lp_provider: str = Field(default="orca_clmm")
    # The one connector the close-out swap goes through; the configured routers when it is not set.
    swap_provider: Optional[str] = Field(default=None)
    trading_pair: str = Field(default="SOL-USDC")
    pool_address: str = Field(default="Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE")
    # RANGE deposits both tokens around the price; BUY is quote only, SELL is base only.
    side: TradeType = Field(default=TradeType.RANGE)
    base_amount: Decimal = Field(default=Decimal("0.03"))
    quote_amount: Decimal = Field(default=Decimal("3"))
    lower_width_pct: Decimal = Field(default=Decimal("0.3"))
    upper_width_pct: Decimal = Field(default=Decimal("0.3"))
    hold_seconds: int = Field(default=60)

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


class GatewayLPExecutorExample(ControllerBase):
    def __init__(self, config: GatewayLPExecutorExampleConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.dex_name, self.trading_type = parse_provider(config.lp_provider)
        self.created_at: Optional[float] = None
        self.stop_sent = False

    async def update_processed_data(self):
        if self.created_at is None:
            connector = self.market_data_provider.connectors[self.config.connector_name]
            pool = await connector.get_pool_info_by_address(self.config.pool_address, self.dex_name, self.trading_type)
            if pool is None:
                raise ValueError(f"No pool {self.config.pool_address} on {self.config.lp_provider}")
            self.processed_data = {"price": Decimal(str(pool.price))}

    def determine_executor_actions(self) -> List[ExecutorAction]:
        now = self.market_data_provider.time()
        if self.created_at is None:
            if "price" not in self.processed_data:
                return []
            price = self.processed_data["price"]
            self.created_at = now
            return [CreateExecutorAction(controller_id=self.config.id, executor_config=LPExecutorConfig(
                timestamp=now,
                connector_name=self.config.connector_name,
                lp_provider=self.config.lp_provider,
                swap_provider=self.config.swap_provider,
                pool_address=self.config.pool_address,
                trading_pair=self.config.trading_pair,
                side=self.config.side,
                lower_price=price * (1 - self.config.lower_width_pct / 100),
                upper_price=price * (1 + self.config.upper_width_pct / 100),
                base_amount=self.config.base_amount,
                quote_amount=self.config.quote_amount,
                keep_position=False,
            ))]
        active = [executor for executor in self.executors_info if executor.is_active]
        if active and not self.stop_sent and now - self.created_at >= self.config.hold_seconds:
            self.stop_sent = True
            return [StopExecutorAction(controller_id=self.config.id, executor_id=active[0].id, keep_position=False)]
        return []

    def to_format_status(self) -> List[str]:
        lines = [
            f"Gateway LP executor on {self.config.lp_provider} {self.config.trading_pair}, close-out swap on "
            f"{self.config.swap_provider or 'the configured routers'}"
        ]
        for executor in self.executors_info:
            info = executor.custom_info or {}
            lines.append(
                f"Executor {executor.id}: {info.get('state')} position {info.get('position_address')} "
                f"close type {executor.close_type}"
            )
        return lines
