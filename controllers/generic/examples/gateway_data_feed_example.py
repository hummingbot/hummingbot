"""Prices of Solana pairs, followed through an AmmGatewayDataFeed and saved to a CSV file.

With no ``swap_provider`` the feed prices on the first router of the client config's
``solana_swap_providers``. Naming one (a router such as ``dflow`` or a pool connector
such as ``orca_clmm``) follows that venue's price alone.
"""
import os
from datetime import datetime
from decimal import Decimal
from typing import List, Optional

import pandas as pd
from pydantic import Field

from hummingbot import data_path
from hummingbot.client.ui.interface_utils import format_df_for_printout
from hummingbot.data_feed.amm_gateway_data_feed import AmmGatewayDataFeed
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction


class GatewayDataFeedExampleConfig(ControllerConfigBase):
    controller_name: str = "examples.gateway_data_feed_example"
    network: str = Field(default="solana-mainnet-beta")
    trading_pairs: List[str] = Field(default=["SOL-USDC"])
    order_amount_in_base: Decimal = Field(default=Decimal("1"))
    # The one connector to price on; the first configured router when it is not set.
    swap_provider: Optional[str] = Field(default=None)
    # Seconds between price fetches. Each fetch asks the router for a buy and a sell quote of
    # every pair, which adds up quickly against a router's rate limit.
    price_interval: float = Field(default=10.0)
    save_interval: int = Field(default=60)  # seconds between saves to the CSV file
    file_name: Optional[str] = Field(default=None)  # without extension; defaults to network_timestamp


class GatewayDataFeedExample(ControllerBase):
    def __init__(self, config: GatewayDataFeedExampleConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.price_history = []
        self.last_save_time = datetime.now()
        self.amm_data_feed = AmmGatewayDataFeed(
            network=config.network,
            trading_pairs=set(config.trading_pairs),
            order_amount_in_base=config.order_amount_in_base,
            update_interval=config.price_interval,
            swap_provider=config.swap_provider,
        )
        name = config.file_name or f"{config.network}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        self.file_path = os.path.join(data_path(), f"{name}.csv")

    async def on_start(self):
        self.logger().info(f"Prices will be saved to: {self.file_path}")
        self.amm_data_feed.start()

    def on_stop(self):
        self.amm_data_feed.stop()
        self._save_data_to_csv()

    async def update_processed_data(self):
        if not self.amm_data_feed.is_ready():
            return
        timestamp = datetime.now()
        for trading_pair, price_info in self.amm_data_feed.price_dict.items():
            self.price_history.append({
                "timestamp": timestamp,
                "trading_pair": trading_pair,
                "swap_provider": price_info.swap_provider,
                "buy_price": float(price_info.buy_price),
                "sell_price": float(price_info.sell_price),
                "mid_price": float((price_info.buy_price + price_info.sell_price) / 2),
            })
        if (timestamp - self.last_save_time).total_seconds() >= self.config.save_interval:
            self._save_data_to_csv()
            self.last_save_time = timestamp

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    def _save_data_to_csv(self):
        if not self.price_history:
            return
        pd.DataFrame(self.price_history).to_csv(
            self.file_path, mode="a", header=not os.path.exists(self.file_path), index=False
        )
        self.logger().info(f"Saved {len(self.price_history)} price records to {self.file_path}")
        self.price_history = []

    def to_format_status(self) -> List[str]:
        if not self.amm_data_feed.is_ready():
            return [f"AMM data feed is waiting for prices of {', '.join(sorted(self.config.trading_pairs))}"]
        rows = [
            {
                "trading_pair": trading_pair,
                "buy_price": float(price.buy_price),
                "sell_price": float(price.sell_price),
                "mid_price": float((price.buy_price + price.sell_price) / 2),
            }
            for trading_pair, price in self.amm_data_feed.price_dict.items()
        ]
        lines = [
            f"AMM data feed on {self.config.network} | Swap provider: {self.amm_data_feed.swap_provider}",
            format_df_for_printout(pd.DataFrame(rows), table_format="psql"),
        ]
        missing = set(self.config.trading_pairs) - set(self.amm_data_feed.price_dict)
        if missing:
            lines.append(f"No price yet for: {', '.join(sorted(missing))}")
        lines.append(f"Output file: {self.file_path} | Records in buffer: {len(self.price_history)}")
        return lines
