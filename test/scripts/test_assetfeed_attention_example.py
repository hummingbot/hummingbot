import json
import unittest
from datetime import date
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from aioresponses import aioresponses

from hummingbot.remote_iface.messages import ExternalEventMessage
from hummingbot.remote_iface.mqtt import MQTTExternalEvents
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from scripts.assetfeed_attention_example import (
    AssetFeedAttentionExample,
    AssetFeedAttentionExampleConfig,
    AssetFeedClient,
    AssetFeedError,
    detect_attention_spike,
    event_topic,
    find_attention_spikes,
    main,
    publish_attention_spikes,
)

TODAY = date(2026, 12, 10)


def make_series(values, end=date(2026, 12, 8)):
    """Daily points ending on `end`, by default two days before TODAY; None keeps a gap in the data."""
    points = []
    for offset, value in enumerate(reversed(values)):
        day = date.fromordinal(end.toordinal() - offset)
        points.append({"date": day.isoformat(), "value": value})
    return list(reversed(points))


class TestDetectAttentionSpike(IsolatedAsyncioWrapperTestCase):
    def test_returns_spike_when_the_latest_day_is_far_above_baseline(self):
        series = make_series([100] * 6 + [300])

        spike = detect_attention_spike("BTC", series, today=TODAY)

        self.assertEqual("BTC", spike["coin"])
        self.assertEqual("2026-12-08", spike["date"])
        self.assertEqual(300, spike["mentions"])
        self.assertEqual(100, spike["baseline"])
        self.assertEqual(3.0, spike["ratio"])

    def test_returns_none_when_attention_is_normal(self):
        series = make_series([100] * 6 + [150])

        self.assertIsNone(detect_attention_spike("BTC", series, today=TODAY))

    def test_ignores_today_because_the_day_is_not_finished(self):
        series = make_series([100] * 6 + [5000], end=TODAY)

        self.assertIsNone(detect_attention_spike("BTC", series, today=TODAY))

    def test_returns_none_when_baseline_is_too_thin(self):
        series = make_series([1] * 6 + [10])

        self.assertIsNone(detect_attention_spike("TINY", series, today=TODAY))

    def test_skips_gaps_when_computing_baseline(self):
        series = make_series([None, None, 100, 100, 100, 100, 400])

        spike = detect_attention_spike("ETH", series, today=TODAY)

        self.assertEqual(100, spike["baseline"])
        self.assertEqual(4.0, spike["ratio"])

    def test_a_last_day_without_a_value_is_left_out(self):
        series = make_series([100] * 5 + [300, None])

        self.assertEqual("2026-12-07", detect_attention_spike("BTC", series, today=TODAY)["date"])
        self.assertIsNone(detect_attention_spike("BTC", make_series([None] * 7), today=TODAY))

    def test_does_not_report_a_day_that_is_too_old(self):
        series = make_series([100] * 6 + [400], end=date(2026, 12, 6))

        self.assertIsNone(detect_attention_spike("BTC", series, today=TODAY))

    def test_returns_none_for_short_or_empty_series(self):
        self.assertIsNone(detect_attention_spike("BTC", [], today=TODAY))
        self.assertIsNone(detect_attention_spike("BTC", make_series([100, 100, 400]), today=TODAY))
        self.assertIsNotNone(detect_attention_spike("BTC", make_series([100, 100, 100, 400]), today=TODAY))

    def test_custom_ratio_threshold(self):
        series = make_series([100] * 6 + [150])

        spike = detect_attention_spike("BTC", series, spike_ratio=1.5, today=TODAY)

        self.assertEqual(1.5, spike["ratio"])


class TestAssetFeedClient(IsolatedAsyncioWrapperTestCase):
    URL = "https://api.assetfeed.com/api/v2/get_chart_data"

    async def test_fetch_mentions_returns_series_and_sends_bearer_key(self):
        series = make_series([10, 20, 30, 10, 20, 30, 10])
        with aioresponses() as mocked:
            mocked.get(
                f"{self.URL}?class=crypto&days=7&identifier=btc&kind=mentions",
                payload={"success": True, "data": {"series": series}},
            )

            async with AssetFeedClient("secret-key") as client:
                result = await client.fetch_mentions("btc")

            request = list(mocked.requests.values())[0][0]
            self.assertEqual("Bearer secret-key", request.kwargs["headers"]["Authorization"])
        self.assertEqual(series, result)

    async def test_fetch_mentions_raises_with_status_on_http_error(self):
        with aioresponses() as mocked:
            mocked.get(
                f"{self.URL}?class=crypto&days=7&identifier=btc&kind=mentions",
                status=401,
                payload={"success": False, "message": "Unauthenticated"},
            )

            async with AssetFeedClient("bad-key") as client:
                with self.assertRaises(AssetFeedError) as context:
                    await client.fetch_mentions("btc")

        self.assertEqual(401, context.exception.status)

    async def test_fetch_mentions_raises_when_payload_is_not_successful(self):
        with aioresponses() as mocked:
            mocked.get(
                f"{self.URL}?class=crypto&days=7&identifier=btc&kind=mentions",
                payload={"success": False},
            )

            async with AssetFeedClient("key") as client:
                with self.assertRaises(AssetFeedError):
                    await client.fetch_mentions("btc")

    async def test_fetch_mentions_raises_when_series_is_missing(self):
        with aioresponses() as mocked:
            mocked.get(
                f"{self.URL}?class=crypto&days=7&identifier=btc&kind=mentions",
                payload={"success": True, "data": {}},
            )

            async with AssetFeedClient("key") as client:
                with self.assertRaises(AssetFeedError):
                    await client.fetch_mentions("btc")

    async def test_client_requires_context_manager(self):
        client = AssetFeedClient("key")

        with self.assertRaises(RuntimeError):
            await client.fetch_mentions("btc")


class TestPublishAttentionSpikes(IsolatedAsyncioWrapperTestCase):
    async def test_publishes_only_coins_with_a_spike(self):
        client = MagicMock()
        client.fetch_mentions = AsyncMock(side_effect=[
            make_series([100] * 6 + [400]),
            make_series([100] * 6 + [110]),
        ])
        publish = AsyncMock()

        spikes = await publish_attention_spikes(client, ["btc", "eth"], publish, today=TODAY)

        self.assertEqual(["BTC"], [s["coin"] for s in spikes])
        publish.assert_awaited_once()
        self.assertEqual("BTC", publish.await_args.args[0]["coin"])

    async def test_skips_coin_without_data_and_keeps_going(self):
        client = MagicMock()
        client.fetch_mentions = AsyncMock(side_effect=[
            AssetFeedError("no data", status=404),
            make_series([100] * 6 + [400]),
        ])
        publish = AsyncMock()

        spikes = await publish_attention_spikes(client, ["nope", "eth"], publish, today=TODAY)

        self.assertEqual(["ETH"], [s["coin"] for s in spikes])

    async def test_stops_on_authentication_or_limit_errors(self):
        for status in (401, 402, 429):
            client = MagicMock()
            client.fetch_mentions = AsyncMock(side_effect=AssetFeedError("denied", status=status))
            publish = AsyncMock()

            with self.assertRaises(AssetFeedError):
                await publish_attention_spikes(client, ["btc"], publish, today=TODAY)

            publish.assert_not_awaited()


class TestRunPublisher(IsolatedAsyncioWrapperTestCase):
    async def test_publishes_event_to_the_bot_external_event_topic(self):
        from scripts.assetfeed_attention_example import event_topic, run_publisher

        self.assertEqual("hbot/mybot/external/event/attention/spike", event_topic("hbot", "mybot"))

        mqtt_client = MagicMock()
        mqtt_client.publish = AsyncMock()
        mqtt_client.__aenter__ = AsyncMock(return_value=mqtt_client)
        mqtt_client.__aexit__ = AsyncMock(return_value=False)
        spike = {"coin": "BTC", "date": "2026-12-09", "mentions": 400, "baseline": 100.0, "ratio": 4.0}

        with patch("scripts.assetfeed_attention_example.aiomqtt.Client", return_value=mqtt_client) as mqtt_cls, \
                patch("scripts.assetfeed_attention_example.AssetFeedClient") as client_cls, \
                patch("scripts.assetfeed_attention_example.publish_attention_spikes", new=AsyncMock()) as publish_spikes:
            client_cls.return_value.__aenter__ = AsyncMock(return_value=client_cls.return_value)
            client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            async def fake_publish_spikes(client, coins, publish, spike_ratio):
                await publish(spike)
                return [spike]

            publish_spikes.side_effect = fake_publish_spikes
            result = await run_publisher(
                api_key="key", coins=["btc"], bot_id="mybot", namespace="hbot",
                host="broker", port=1884, username="u", password="p",
            )

        self.assertEqual([spike], result)
        mqtt_cls.assert_called_once_with(hostname="broker", port=1884, username="u", password="p")
        topic, payload = mqtt_client.publish.await_args.args
        self.assertEqual("hbot/mybot/external/event/attention/spike", topic)
        self.assertEqual({"type": "eevent", "data": spike}, json.loads(payload))


class TestFindAttentionSpikes(IsolatedAsyncioWrapperTestCase):
    async def test_returns_spikes_without_publishing_anything(self):
        spike = {"coin": "BTC", "date": "2026-12-09", "mentions": 400, "baseline": 100.0, "ratio": 4.0}
        with patch("scripts.assetfeed_attention_example.AssetFeedClient") as client_cls, \
                patch("scripts.assetfeed_attention_example.publish_attention_spikes", new=AsyncMock()) as publish_spikes:
            client_cls.return_value.__aenter__ = AsyncMock(return_value=client_cls.return_value)
            client_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            publish_spikes.return_value = [spike]

            result = await find_attention_spikes("key", ["btc"], spike_ratio=3.0)

        self.assertEqual([spike], result)
        self.assertEqual(3.0, publish_spikes.await_args.kwargs["spike_ratio"])
        noop_publish = publish_spikes.await_args.args[2]
        self.assertIsNone(await noop_publish(spike))


class TestEventCompatibility(unittest.TestCase):
    def test_hummingbot_decodes_published_event_as_attention_spike(self):
        spike = {"coin": "BTC", "date": "2026-12-09", "mentions": 400, "baseline": 100.0, "ratio": 4.0}
        topic = event_topic("hbot", "mybot")
        payload = json.loads(json.dumps({"type": "eevent", "data": spike}))

        name = MQTTExternalEvents._event_uri_to_name(MagicMock(), topic)
        message = ExternalEventMessage(**payload)

        self.assertEqual("attention.spike", name)
        self.assertEqual(spike, message.data)


class TestAssetFeedAttentionExample(IsolatedAsyncioWrapperTestCase):
    def setUp(self):
        self.config = AssetFeedAttentionExampleConfig()
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory") as self.factory:
            with patch("asyncio.create_task", return_value=MagicMock()):
                with patch("hummingbot.strategy.strategy_v2_base.ExecutorOrchestrator"):
                    with patch("hummingbot.strategy.strategy_v2_base.MarketDataProvider"):
                        self.strategy = AssetFeedAttentionExample({}, self.config)
        self.strategy.logger().setLevel(1)

    def event(self, **data):
        message = MagicMock()
        message.data = data
        return message

    def test_registers_listener_for_spike_events(self):
        self.factory.create_async.assert_called_once_with("attention.spike", self.strategy.on_attention_spike)

    def test_stores_latest_spike_per_coin(self):
        self.strategy.on_attention_spike(self.event(coin="BTC", mentions=400, baseline=100.0, ratio=4.0), "attention.spike")
        self.strategy.on_attention_spike(self.event(coin="BTC", mentions=500, baseline=100.0, ratio=5.0), "attention.spike")

        self.assertEqual(5.0, self.strategy.spikes["BTC"]["ratio"])
        self.assertEqual(1, len(self.strategy.spikes))

    def test_ignores_a_repeated_event_for_the_same_day(self):
        with patch.object(self.strategy, "logger") as logger:
            for _ in range(2):
                self.strategy.on_attention_spike(self.event(coin="BTC", date="2026-12-08", ratio=4.0), "attention.spike")

        logger.return_value.info.assert_called_once()

    def test_ignores_event_without_coin(self):
        self.strategy.on_attention_spike(self.event(mentions=400), "attention.spike")

        self.assertEqual({}, self.strategy.spikes)

    def test_format_status_lists_spikes(self):
        self.assertIn("No attention spikes", self.strategy.format_status())
        self.strategy.on_attention_spike(self.event(coin="ETH", mentions=300, baseline=100.0, ratio=3.0), "attention.spike")

        status = self.strategy.format_status()

        self.assertIn("ETH", status)
        self.assertIn("3.0x", status)

    async def test_on_stop_removes_listener(self):
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory") as factory:
            with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock):
                await self.strategy.on_stop()

        factory.remove_listener.assert_called_once_with("attention.spike", self.strategy.on_attention_spike)

    async def test_on_stop_also_runs_the_base_stop(self):
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory"):
            with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock) as base_stop:
                await self.strategy.on_stop()

        base_stop.assert_awaited_once()

    async def test_on_stop_runs_the_base_stop_even_when_removing_the_listener_fails(self):
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory") as factory:
            factory.remove_listener.side_effect = Exception("MQTTGateway is offline!")
            with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock) as base_stop:
                await self.strategy.on_stop()

        base_stop.assert_awaited_once()

    def test_listener_registration_failure_does_not_crash_the_script(self):
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory") as factory:
            factory.create_async.side_effect = Exception("MQTTGateway is offline!")
            with patch("asyncio.create_task", return_value=MagicMock()):
                with patch("hummingbot.strategy.strategy_v2_base.ExecutorOrchestrator"):
                    with patch("hummingbot.strategy.strategy_v2_base.MarketDataProvider"):
                        strategy = AssetFeedAttentionExample({}, self.config)

        self.assertEqual({}, strategy.spikes)

    async def test_on_stop_does_nothing_when_listener_was_never_registered(self):
        with patch("scripts.assetfeed_attention_example.ExternalEventFactory") as factory:
            factory.create_async.side_effect = Exception("MQTTGateway is offline!")
            with patch("asyncio.create_task", return_value=MagicMock()):
                with patch("hummingbot.strategy.strategy_v2_base.ExecutorOrchestrator"):
                    with patch("hummingbot.strategy.strategy_v2_base.MarketDataProvider"):
                        strategy = AssetFeedAttentionExample({}, self.config)
            factory.remove_listener.side_effect = Exception("MQTTGateway is offline!")

            with patch.object(StrategyV2Base, "on_stop", new_callable=AsyncMock):
                await strategy.on_stop()

        factory.remove_listener.assert_not_called()


class TestMain(unittest.TestCase):
    def test_dry_run_prints_spikes_and_does_not_need_a_bot_id(self):
        spike = {"coin": "BTC", "date": "2026-12-09", "mentions": 400, "baseline": 100.0, "ratio": 4.0}
        with patch.dict("os.environ", {"ASSETFEED_API_KEY": "key"}, clear=True), \
                patch("scripts.assetfeed_attention_example.find_attention_spikes", new=AsyncMock(return_value=[spike])) as find, \
                patch("scripts.assetfeed_attention_example.run_publisher", new=AsyncMock()) as run, \
                patch("builtins.print") as printed:
            result = main(["--coins", "btc", "--dry-run"])

        self.assertEqual(0, result)
        find.assert_awaited_once_with("key", ["btc"], spike_ratio=2.0)
        run.assert_not_awaited()
        self.assertIn("BTC", printed.call_args_list[0].args[0])

    def test_requires_bot_id_when_not_a_dry_run(self):
        with patch.dict("os.environ", {"ASSETFEED_API_KEY": "key"}, clear=True), \
                patch("sys.stderr"), self.assertRaises(SystemExit) as context:
            main(["--coins", "btc"])

        self.assertEqual(2, context.exception.code)

    def test_returns_error_code_when_api_key_is_not_set(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(2, main(["--bot-id", "mybot", "--coins", "btc"]))

    def test_runs_publisher_with_parsed_arguments(self):
        with patch.dict("os.environ", {"ASSETFEED_API_KEY": "key"}, clear=True), \
                patch("scripts.assetfeed_attention_example.run_publisher", new=AsyncMock(return_value=[{"coin": "BTC"}])) as run:
            result = main(["--bot-id", "mybot", "--coins", "btc, eth,,", "--port", "1884", "--spike-ratio", "3"])

        self.assertEqual(0, result)
        run.assert_awaited_once_with(
            "key", ["btc", "eth"], "mybot", namespace="hbot", host="localhost", port=1884,
            username=None, password=None, spike_ratio=3.0,
        )
