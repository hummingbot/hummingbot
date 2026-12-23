"""
Following how much people write about your coins with the AssetFeed data feed.

Set your AssetFeed API key (https://assetfeed.com/market-data/api) in the `ASSETFEED_API_KEY` environment variable
before starting the client, then run `create --v2-config assetfeed_data_feed_example` once and
`start --v2 <the config file that was created>`.

The script starts `AssetFeedDataFeed`, which reads the daily number of news and social mentions of each coin.
The data arrives with a delay, so the script works with the latest day that has data. When a coin was mentioned
much more than usual on that day, the script logs it once and lists it in `status`. It places no orders. `on_attention_spike` is the place for your own reaction, for example pausing a
market maker or widening spreads.

A spike says that people write about a coin much more than usual. It does not say which way the price will go.
"""
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pydantic import Field

from hummingbot.data_feed.assetfeed_data_feed import AssetFeedDataFeed
from hummingbot.data_feed.assetfeed_data_feed.assetfeed_constants import DEFAULT_SPIKE_RATIO
from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase


class AssetFeedDataFeedExampleConfig(StrategyV2ConfigBase):
    script_file_name: str = Field(default_factory=lambda: os.path.basename(__file__))
    coins: str = Field("btc,eth,sol", json_schema_extra={
        "prompt": "Coins to follow, comma separated (e.g. btc,eth,sol)", "prompt_on_new": True})
    spike_ratio: float = Field(DEFAULT_SPIKE_RATIO, json_schema_extra={
        "prompt": "How many times above the recent average a day has to be to count as a spike",
        "prompt_on_new": False})


class AssetFeedDataFeedExample(StrategyV2Base):
    """
    Shows how to use the AssetFeedDataFeed inside a script.
    """

    def __init__(self, connectors, config: AssetFeedDataFeedExampleConfig):
        super().__init__(connectors, config)
        self.config = config
        self._reported_spikes: Dict[str, str] = {}
        self.data_feed: Optional[AssetFeedDataFeed] = None
        api_key = os.environ.get("ASSETFEED_API_KEY", "")
        coins = [coin.strip() for coin in config.coins.split(",") if coin.strip()]
        if not api_key:
            self.logger().warning("Set the ASSETFEED_API_KEY environment variable, no data will be read.")
        elif not coins:
            self.logger().warning("No coins to follow, set `coins` in the config.")
        else:
            self.data_feed = AssetFeedDataFeed(coins=coins, api_key=api_key, spike_ratio=config.spike_ratio)
            self.data_feed.start()

    async def on_stop(self):
        if self.data_feed is not None:
            self.data_feed.stop()
        await super().on_stop()

    def on_tick(self):
        if self.data_feed is None or not self.data_feed.ready:
            return
        for coin, spike in self.data_feed.spikes.items():
            if self._reported_spikes.get(coin) != spike["date"]:
                self._reported_spikes[coin] = spike["date"]
                self.on_attention_spike(spike)

    def on_attention_spike(self, spike: Dict[str, Any]) -> None:
        self.logger().info(
            f"Attention spike for {spike['coin']}: {spike['mentions']} mentions on {spike['date']}, "
            f"{spike['ratio']}x the recent average"
        )

    def format_status(self) -> str:
        if self.data_feed is None:
            return "The AssetFeed data feed is not running, check ASSETFEED_API_KEY and the coins in the config."
        if not self.data_feed.ready:
            return "Waiting for the first AssetFeed update."
        today = datetime.now(timezone.utc).date().isoformat()
        lines = ["AssetFeed mentions (latest day with data):"]
        for coin in self.data_feed.coins:
            finished = [p for p in self.data_feed.get_mentions(coin) if p["date"] < today and p["value"] is not None]
            if not finished:
                lines.append(f"  {coin}: no data")
                continue
            latest = finished[-1]
            spike = self.data_feed.get_spike(coin)
            note = f", spike {spike['ratio']}x" if spike else ""
            lines.append(f"  {coin}: {latest['value']} mentions on {latest['date']}{note}")
        return "\n".join(lines)
