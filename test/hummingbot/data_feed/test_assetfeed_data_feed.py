import asyncio
import re
from datetime import date, datetime, timedelta, timezone
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.logger_mixin_for_test import LoggerMixinForTest, LogLevel
from unittest.mock import AsyncMock, patch

from aioresponses import aioresponses

from hummingbot.core.network_iterator import NetworkStatus
from hummingbot.data_feed.assetfeed_data_feed import (
    AssetFeedDataFeed,
    AssetFeedError,
    assetfeed_constants as CONSTANTS,
    detect_attention_spike,
)

TODAY = date(2026, 12, 10)


def make_series(values, end=date(2026, 12, 8)):
    """Daily points ending on `end`, by default two days before TODAY; None keeps a gap in the data."""
    points = []
    for offset, value in enumerate(reversed(values)):
        day = date.fromordinal(end.toordinal() - offset)
        points.append({"date": day.isoformat(), "value": value})
    return list(reversed(points))


def mentions_url():
    return re.compile(rf"^{re.escape(CONSTANTS.BASE_REST_URL + CONSTANTS.MENTIONS_ENDPOINT)}.*")


def mentions_payload(series):
    return {"success": True, "data": {"series": series}}


class TestDetectAttentionSpike(IsolatedAsyncioWrapperTestCase):
    def test_returns_spike_when_the_latest_day_is_far_above_baseline(self):
        spike = detect_attention_spike("btc", make_series([100] * 6 + [300]), today=TODAY)

        self.assertEqual({"coin": "BTC", "date": "2026-12-08", "mentions": 300, "baseline": 100.0, "ratio": 3.0}, spike)

    def test_returns_none_when_attention_is_normal(self):
        self.assertIsNone(detect_attention_spike("BTC", make_series([100] * 6 + [150]), today=TODAY))

    def test_ignores_today_because_the_day_is_not_finished(self):
        self.assertIsNone(detect_attention_spike("BTC", make_series([100] * 6 + [5000], end=TODAY), today=TODAY))

    def test_uses_the_latest_day_that_arrived(self):
        series = make_series([100] * 6 + [400], end=date(2026, 12, 7))

        self.assertEqual("2026-12-07", detect_attention_spike("BTC", series, today=TODAY)["date"])

    def test_returns_none_when_baseline_is_too_thin(self):
        self.assertIsNone(detect_attention_spike("BTC", make_series([1] * 6 + [10]), today=TODAY))

    def test_returns_none_for_short_or_empty_series(self):
        self.assertIsNone(detect_attention_spike("BTC", [], today=TODAY))
        self.assertIsNone(detect_attention_spike("BTC", make_series([100, 100, 400]), today=TODAY))
        self.assertIsNotNone(detect_attention_spike("BTC", make_series([100, 100, 100, 400]), today=TODAY))

    def test_a_last_day_without_a_value_is_left_out(self):
        series = make_series([100] * 5 + [300, None])

        self.assertEqual("2026-12-07", detect_attention_spike("BTC", series, today=TODAY)["date"])
        self.assertIsNone(detect_attention_spike("BTC", make_series([None] * 7), today=TODAY))

    def test_gaps_in_history_are_left_out_of_the_baseline(self):
        series = make_series([100, 100, None, None, 100, 100, 300])

        self.assertEqual(3.0, detect_attention_spike("BTC", series, today=TODAY)["ratio"])

    def test_spike_ratio_can_be_changed(self):
        series = make_series([100] * 6 + [150])

        self.assertIsNotNone(detect_attention_spike("BTC", series, spike_ratio=1.5, today=TODAY))

    def test_uses_current_utc_date_by_default(self):
        with patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.datetime") as datetime_mock:
            datetime_mock.now.return_value.date.return_value = TODAY

            spike = detect_attention_spike("BTC", make_series([100] * 6 + [300]))

        self.assertEqual(3.0, spike["ratio"])


class TestAssetFeedDataFeed(IsolatedAsyncioWrapperTestCase, LoggerMixinForTest):
    def setUp(self) -> None:
        super().setUp()
        self.data_feed = AssetFeedDataFeed(coins=[" btc", "eth", ""], api_key="test-key")
        self.set_loggers(loggers=[self.data_feed.logger()])

    def test_name_and_coins(self):
        self.assertEqual("assetfeed_api", self.data_feed.name)
        self.assertEqual(["BTC", "ETH"], self.data_feed.coins)
        self.assertEqual(CONSTANTS.BASE_REST_URL, self.data_feed.health_check_endpoint)
        self.assertFalse(self.data_feed.ready)

    async def test_check_network_does_not_call_the_api(self):
        with aioresponses() as mock_api:
            status = await self.data_feed.check_network()

        self.assertEqual(NetworkStatus.CONNECTED, status)
        self.assertEqual(0, len(mock_api.requests))

    @aioresponses()
    async def test_refresh_stores_mentions_and_spikes(self, mock_api):
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 6 + [300])), repeat=True)

        with patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.datetime") as datetime_mock:
            datetime_mock.now.return_value.date.return_value = TODAY
            await self.data_feed._refresh()

            self.assertEqual(3.0, self.data_feed.get_spike("btc")["ratio"])
            self.assertEqual({"BTC", "ETH"}, set(self.data_feed.spikes))
            self.assertIsNone(self.data_feed.get_spike("doge"))

        self.assertTrue(self.data_feed.ready)
        self.assertEqual(7, len(self.data_feed.get_mentions("btc")))
        self.assertEqual([], self.data_feed.get_mentions("doge"))

    @aioresponses()
    async def test_spikes_are_hidden_once_their_day_is_too_old(self, mock_api):
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 6 + [300])), repeat=True)

        with patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.datetime") as datetime_mock:
            datetime_mock.now.return_value.date.return_value = TODAY
            await self.data_feed._refresh()
            self.assertEqual({"BTC", "ETH"}, set(self.data_feed.spikes))

            datetime_mock.now.return_value.date.return_value = date(2026, 12, 11)
            self.assertEqual({"BTC", "ETH"}, set(self.data_feed.spikes))

            datetime_mock.now.return_value.date.return_value = date(2026, 12, 12)
            self.assertEqual({}, self.data_feed.spikes)
            self.assertIsNone(self.data_feed.get_spike("btc"))

    @aioresponses()
    async def test_refresh_sends_key_and_query(self, mock_api):
        feed = AssetFeedDataFeed(coins=["btc"], api_key="test-key")
        mock_api.get(mentions_url(), payload=mentions_payload([]))

        await feed._refresh()

        (method, url), calls = next(iter(mock_api.requests.items()))
        self.assertEqual("GET", method)
        self.assertEqual("Bearer test-key", calls[0].kwargs["headers"]["Authorization"])
        self.assertEqual(
            {"class": "crypto", "identifier": "BTC", "kind": "mentions", "days": "7"},
            dict(url.query))

    @aioresponses()
    async def test_refresh_finds_a_spike_in_seven_days_ending_the_day_before_yesterday(self, mock_api):
        end = datetime.now(timezone.utc).date() - timedelta(days=2)
        feed = AssetFeedDataFeed(coins=["btc"], api_key="test-key")
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 6 + [300], end=end)))

        await feed._refresh()

        self.assertEqual(7, len(feed.get_mentions("btc")))
        self.assertEqual(end.isoformat(), feed.get_spike("btc")["date"])
        self.assertEqual(3.0, feed.get_spike("btc")["ratio"])

    @aioresponses()
    async def test_refresh_removes_a_spike_that_is_over(self, mock_api):
        self.data_feed._spikes["BTC"] = {"coin": "BTC"}
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 7)), repeat=True)

        with patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.datetime") as datetime_mock:
            datetime_mock.now.return_value.date.return_value = TODAY
            await self.data_feed._refresh()

        self.assertNotIn("BTC", self.data_feed.spikes)

    @aioresponses()
    async def test_refresh_skips_coins_the_api_does_not_know(self, mock_api):
        mock_api.get(mentions_url(), status=404)
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 7)))

        await self.data_feed._refresh()

        self.assertEqual([], self.data_feed.get_mentions("btc"))
        self.assertEqual(7, len(self.data_feed.get_mentions("eth")))
        self.assertTrue(self.data_feed.ready)

    @aioresponses()
    async def test_refresh_is_not_ready_without_any_data(self, mock_api):
        mock_api.get(mentions_url(), status=404, repeat=True)

        await self.data_feed._refresh()

        self.assertFalse(self.data_feed.ready)

    @aioresponses()
    async def test_refresh_drops_data_and_spike_of_a_coin_the_api_no_longer_knows(self, mock_api):
        feed = AssetFeedDataFeed(coins=["btc"], api_key="test-key")
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 6 + [300])))
        mock_api.get(mentions_url(), status=404)

        with patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.datetime") as datetime_mock:
            datetime_mock.now.return_value.date.return_value = TODAY
            await feed._refresh()
            self.assertIn("BTC", feed.spikes)

            await feed._refresh()

        self.assertNotIn("BTC", feed.spikes)
        self.assertEqual([], feed.get_mentions("btc"))

    @aioresponses()
    async def test_refresh_raises_on_unexpected_payload(self, mock_api):
        mock_api.get(mentions_url(), payload={"success": False}, repeat=True)

        with self.assertRaises(AssetFeedError) as context:
            await self.data_feed._refresh()

        self.assertEqual(200, context.exception.status)

    @aioresponses()
    async def test_refresh_raises_on_server_error(self, mock_api):
        mock_api.get(mentions_url(), status=500, repeat=True)

        with self.assertRaises(AssetFeedError) as context:
            await self.data_feed._refresh()

        self.assertEqual(500, context.exception.status)

    @aioresponses()
    async def test_refresh_updates_the_other_coins_when_one_coin_fails(self, mock_api):
        mock_api.get(mentions_url(), status=500)
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 7)))

        with self.assertRaises(AssetFeedError) as context:
            await self.data_feed._refresh()

        self.assertEqual(500, context.exception.status)
        self.assertEqual([], self.data_feed.get_mentions("btc"))
        self.assertEqual(7, len(self.data_feed.get_mentions("eth")))
        self.assertTrue(self.data_feed.ready)

    @aioresponses()
    async def test_refresh_keeps_the_last_data_of_a_coin_that_failed(self, mock_api):
        old_series = make_series([100] * 7)
        self.data_feed._mentions_dict["BTC"] = old_series
        mock_api.get(mentions_url(), status=500)
        mock_api.get(mentions_url(), payload=mentions_payload(make_series([200] * 7)))

        with self.assertRaises(AssetFeedError):
            await self.data_feed._refresh()

        self.assertEqual(old_series, self.data_feed.get_mentions("btc"))

    async def test_refresh_stops_the_round_when_the_key_is_rejected_or_the_limit_is_reached(self):
        for status in (CONSTANTS.UNAUTHORIZED_STATUSES[0], CONSTANTS.RATE_LIMITED_STATUS):
            with self.subTest(status=status), aioresponses() as mock_api:
                feed = AssetFeedDataFeed(coins=["btc", "eth", "sol"], api_key="test-key")
                mock_api.get(mentions_url(), payload=mentions_payload(make_series([100] * 7)))
                mock_api.get(mentions_url(), status=status, repeat=True)

                with self.assertRaises(AssetFeedError) as context:
                    await feed._refresh()

                self.assertEqual(status, context.exception.status)
                self.assertEqual(2, sum(len(calls) for calls in mock_api.requests.values()))
                self.assertEqual(7, len(feed.get_mentions("btc")))
                self.assertEqual([], feed.get_mentions("sol"))
                self.assertTrue(feed.ready)

    @patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.AssetFeedDataFeed._sleep",
           new_callable=AsyncMock)
    @patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.AssetFeedDataFeed._refresh",
           new_callable=AsyncMock)
    async def test_refresh_loop_stops_when_the_key_is_rejected(self, refresh_mock, sleep_mock):
        refresh_mock.side_effect = AssetFeedError("denied", status=401)

        await self.data_feed._refresh_loop()

        self.assertEqual(1, refresh_mock.call_count)
        sleep_mock.assert_not_awaited()
        self.assertTrue(self.is_logged(
            LogLevel.ERROR, "AssetFeed API key is not authorized. Please check your API key."))
        self.assertEqual(NetworkStatus.NOT_CONNECTED, await self.data_feed.check_network())

    @patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.AssetFeedDataFeed._sleep",
           new_callable=AsyncMock)
    @patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.AssetFeedDataFeed._refresh",
           new_callable=AsyncMock)
    async def test_refresh_loop_keeps_going_after_a_rate_limit_and_other_errors(self, refresh_mock, sleep_mock):
        refresh_mock.side_effect = [
            AssetFeedError("limit", status=429),
            AssetFeedError("broken", status=500),
            Exception("boom"),
            asyncio.CancelledError(),
        ]

        with self.assertRaises(asyncio.CancelledError):
            await self.data_feed._refresh_loop()

        self.assertEqual(4, refresh_mock.call_count)
        self.assertEqual(3, sleep_mock.await_count)
        sleep_mock.assert_awaited_with(delay=CONSTANTS.DEFAULT_UPDATE_INTERVAL)
        self.assertTrue(self.is_logged(
            LogLevel.WARNING, "AssetFeed request limit reached, the next update will try again."))
        self.assertTrue(self.is_logged(
            LogLevel.WARNING, "Could not update AssetFeed mentions: broken"))
        self.assertTrue(any(
            record.getMessage() == "Unexpected error while updating AssetFeed mentions."
            for record in self.log_records))

    @patch("hummingbot.data_feed.assetfeed_data_feed.assetfeed_data_feed.AssetFeedDataFeed._refresh_loop",
           new_callable=AsyncMock)
    async def test_start_and_stop_network(self, _):
        await self.data_feed.start_network()
        first_task = self.data_feed._refresh_task
        self.assertIsNotNone(first_task)

        await self.data_feed.start_network()
        await asyncio.sleep(0)
        self.assertTrue(first_task.cancelled() or first_task.done())

        await self.data_feed.stop_network()
        self.assertIsNone(self.data_feed._refresh_task)

    async def test_sleep_waits(self):
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            await AssetFeedDataFeed._sleep(delay=5)

        sleep_mock.assert_awaited_once_with(5)
