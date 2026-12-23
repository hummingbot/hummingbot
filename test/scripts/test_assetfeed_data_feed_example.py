import os
from datetime import date, datetime, timedelta, timezone
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from scripts.assetfeed_data_feed_example import AssetFeedDataFeedExample, AssetFeedDataFeedExampleConfig


def make_series(values):
    """Daily points ending the day before yesterday (UTC)."""
    latest = datetime.now(timezone.utc).date() - timedelta(days=2)
    return [
        {"date": date.fromordinal(latest.toordinal() - offset).isoformat(), "value": value}
        for offset, value in enumerate(reversed(values))
    ][::-1]


class TestAssetFeedDataFeedExample(IsolatedAsyncioWrapperTestCase):
    def build(self, api_key="test-key", coins="btc,eth"):
        config = AssetFeedDataFeedExampleConfig(coins=coins)
        env = {"ASSETFEED_API_KEY": api_key} if api_key else {}
        with patch.dict(os.environ, env, clear=False):
            if not api_key:
                os.environ.pop("ASSETFEED_API_KEY", None)
            with patch("scripts.assetfeed_data_feed_example.AssetFeedDataFeed") as feed_class:
                with patch("asyncio.create_task", return_value=MagicMock()):
                    with patch("hummingbot.strategy.strategy_v2_base.ExecutorOrchestrator"):
                        with patch("hummingbot.strategy.strategy_v2_base.MarketDataProvider"):
                            strategy = AssetFeedDataFeedExample({}, config)
        strategy.logger().setLevel(1)
        return strategy, feed_class

    def test_starts_the_feed_with_the_configured_coins(self):
        strategy, feed_class = self.build()

        feed_class.assert_called_once_with(coins=["btc", "eth"], api_key="test-key", spike_ratio=2.0)
        feed_class.return_value.start.assert_called_once_with()
        self.assertIs(feed_class.return_value, strategy.data_feed)

    def test_does_not_start_without_a_key(self):
        strategy, feed_class = self.build(api_key="")

        feed_class.assert_not_called()
        self.assertIsNone(strategy.data_feed)
        self.assertIn("not running", strategy.format_status())
        strategy.on_tick()

    def test_does_not_start_without_coins(self):
        strategy, feed_class = self.build(coins=" , ")

        feed_class.assert_not_called()
        self.assertIsNone(strategy.data_feed)

    def test_on_tick_reports_each_spike_once(self):
        strategy, _ = self.build()
        strategy.data_feed.ready = True
        strategy.data_feed.spikes = {"BTC": {"coin": "BTC", "date": "2026-12-09", "mentions": 300, "ratio": 3.0}}
        strategy.on_attention_spike = MagicMock()

        strategy.on_tick()
        strategy.on_tick()
        strategy.data_feed.spikes = {"BTC": {"coin": "BTC", "date": "2026-12-10", "mentions": 400, "ratio": 4.0}}
        strategy.on_tick()

        self.assertEqual(2, strategy.on_attention_spike.call_count)

    def test_on_tick_waits_until_the_feed_is_ready(self):
        strategy, _ = self.build()
        strategy.data_feed.ready = False
        strategy.data_feed.spikes = {"BTC": {"coin": "BTC", "date": "2026-12-09"}}
        strategy.on_attention_spike = MagicMock()

        strategy.on_tick()

        strategy.on_attention_spike.assert_not_called()

    def test_on_attention_spike_logs_the_numbers(self):
        strategy, _ = self.build()
        with patch.object(strategy, "logger") as logger:
            strategy.on_attention_spike({"coin": "ETH", "date": "2026-12-09", "mentions": 2480, "ratio": 3.1})

        message = logger.return_value.info.call_args[0][0]
        self.assertIn("ETH", message)
        self.assertIn("2480 mentions", message)
        self.assertIn("3.1x", message)

    def test_format_status_while_waiting_and_with_data(self):
        strategy, _ = self.build()
        strategy.data_feed.ready = False
        self.assertIn("Waiting", strategy.format_status())

        strategy.data_feed.ready = True
        strategy.data_feed.coins = ["BTC", "ETH", "DOGE"]
        series = make_series([100] * 6 + [300])
        strategy.data_feed.get_mentions.side_effect = lambda coin: series if coin == "BTC" else []
        strategy.data_feed.get_spike.side_effect = lambda coin: {"ratio": 3.0} if coin == "BTC" else None

        status = strategy.format_status()

        self.assertIn("BTC: 300 mentions", status)
        self.assertIn("spike 3.0x", status)
        self.assertIn("ETH: no data", status)

    def test_format_status_leaves_out_the_unfinished_day(self):
        strategy, _ = self.build()
        strategy.data_feed.ready = True
        strategy.data_feed.coins = ["BTC"]
        today = datetime.now(timezone.utc).date().isoformat()
        series = make_series([100] * 6 + [200]) + [{"date": today, "value": 5}]
        strategy.data_feed.get_mentions.side_effect = lambda coin: series
        strategy.data_feed.get_spike.side_effect = lambda coin: None

        self.assertIn("BTC: 200 mentions", strategy.format_status())

    async def test_on_stop_stops_the_feed_and_runs_the_base_stop(self):
        strategy, _ = self.build()
        with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock) as base_stop:
            await strategy.on_stop()

        strategy.data_feed.stop.assert_called_once_with()
        base_stop.assert_awaited_once()

    async def test_on_stop_without_a_feed(self):
        strategy, _ = self.build(api_key="")
        with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock) as base_stop:
            await strategy.on_stop()

        base_stop.assert_awaited_once()
