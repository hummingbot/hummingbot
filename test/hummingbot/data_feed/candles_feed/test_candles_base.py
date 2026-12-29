import asyncio
import json
import os
import re
import time
from abc import ABC
from collections import deque
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
from aioresponses import aioresponses

from hummingbot.connector.test_support.network_mocking_assistant import NetworkMockingAssistant
from hummingbot.data_feed.candles_feed.binance_spot_candles.binance_spot_candles import BinanceSpotCandles
from hummingbot.data_feed.candles_feed.candles_base import CandlesBase


class TestCandlesBase(IsolatedAsyncioWrapperTestCase, ABC):
    __test__ = False
    level = 0

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.trading_pair: str | None = None
        cls.interval: str | None = None
        cls.ex_trading_pair: str | None = None
        cls.max_records: int | None = None

    def setUp(self) -> None:
        super().setUp()
        self.data_feed: CandlesBase | None = None
        self.start_time = 10e6
        self.end_time = 10e17

        self.log_records = []

    async def asyncSetUp(self):
        self.mocking_assistant = NetworkMockingAssistant()
        self.resume_test_event = asyncio.Event()

    def handle(self, record):
        self.log_records.append(record)

    def is_logged(self, log_level: str, message: str) -> bool:
        return any(
            record.levelname == log_level and record.getMessage() == message for
            record in self.log_records)

    def _candles_data_mock(self):
        return deque(self.get_fetch_candles_data_mock()[-4:])

    @staticmethod
    def get_candles_rest_data_mock():
        """
        Returns a mock response from the exchange REST API endpoint. At least it must contain four candles.
        """
        raise NotImplementedError

    def get_fetch_candles_data_mock(self):
        raise NotImplementedError

    @staticmethod
    def get_candles_ws_data_mock_1():
        raise NotImplementedError

    @staticmethod
    def get_candles_ws_data_mock_2():
        raise NotImplementedError

    @staticmethod
    def _success_subscription_mock():
        raise NotImplementedError

    def test_initialization(self):
        self.assertEqual(self.data_feed._trading_pair, self.trading_pair)
        self.assertEqual(self.data_feed.interval, self.interval)
        self.assertEqual(len(self.data_feed._candles), 0)
        self.assertEqual(self.data_feed._candles.maxlen, self.max_records)

    def test_ready_property(self):
        self.assertFalse(self.data_feed.ready)
        self.data_feed._candles.extend(range(self.max_records))
        self.assertTrue(self.data_feed.ready)

    def test_candles_df_property(self):
        self.data_feed._candles.extend(self._candles_data_mock())
        expected_df = pd.DataFrame(self._candles_data_mock(), columns=self.data_feed.columns, dtype=float)

        pd.testing.assert_frame_equal(self.data_feed.candles_df, expected_df)

    def test_get_exchange_trading_pair(self):
        result = self.data_feed.get_exchange_trading_pair(self.trading_pair)
        self.assertEqual(result, self.ex_trading_pair)

    def test_attach_connector_sets_reference_and_shares_throttler(self):
        # No connector by default (standalone); attach_connector wires the backing connector and,
        # when the connector exposes a throttler, the feed reuses that exact instance.
        self.assertIsNone(self.data_feed._connector)
        shared_throttler = MagicMock()
        connector = MagicMock(throttler=shared_throttler)
        self.data_feed.attach_connector(connector)
        self.assertIs(self.data_feed._connector, connector)
        shared_throttler.add_rate_limits.assert_called_once_with(self.data_feed.rate_limits)
        self.assertIs(self.data_feed._api_factory._throttler, shared_throttler)

    def test_attach_connector_without_throttler_keeps_own(self):
        # A connector with no throttler (e.g. Gateway): the feed keeps its own request factory.
        own_factory = self.data_feed._api_factory
        connector = MagicMock(throttler=None)
        self.data_feed.attach_connector(connector)
        self.assertIs(self.data_feed._connector, connector)
        self.assertIs(self.data_feed._api_factory, own_factory)

    async def test_resolve_exchange_symbol_without_connector_uses_fallback(self):
        # Standalone: the symbol is resolved by the subclass' own get_exchange_trading_pair.
        self.data_feed._connector = None
        expected = self.data_feed.get_exchange_trading_pair(self.data_feed._trading_pair)
        resolved = await self.data_feed._resolve_exchange_symbol()
        self.assertEqual(resolved, expected)

    async def test_resolve_exchange_symbol_with_connector_uses_symbol_map(self):
        # Backed by a connector: the symbol comes from the connector's public symbol map.
        connector = MagicMock(throttler=None)
        connector.exchange_symbol_associated_to_pair = AsyncMock(return_value="CONNECTOR-SYMBOL")
        self.data_feed.attach_connector(connector)
        resolved = await self.data_feed._resolve_exchange_symbol()
        self.assertEqual(resolved, "CONNECTOR-SYMBOL")
        connector.exchange_symbol_associated_to_pair.assert_awaited_once_with(self.trading_pair)

    async def test_resolve_exchange_symbol_connector_failure_falls_back(self):
        # If the connector lookup raises (map not ready, pair absent), fall back to standalone logic.
        connector = MagicMock(throttler=None)
        connector.exchange_symbol_associated_to_pair = AsyncMock(side_effect=KeyError(self.trading_pair))
        self.data_feed.attach_connector(connector)
        expected = self.data_feed.get_exchange_trading_pair(self.data_feed._trading_pair)
        resolved = await self.data_feed._resolve_exchange_symbol()
        self.assertEqual(resolved, expected)

    async def test_initialize_exchange_data_resolves_symbol_via_connector(self):
        # The idempotent wrapper re-resolves _ex_trading_pair through the connector before the
        # subclass hook runs, and only once per network lifecycle.
        connector = MagicMock(throttler=None)
        connector.exchange_symbol_associated_to_pair = AsyncMock(return_value="CONNECTOR-SYMBOL")
        self.data_feed.attach_connector(connector)
        # Ensure a clean lifecycle: some subclasses' setUp may have already initialised the data.
        self.data_feed._exchange_data_initialized = False
        with patch.object(self.data_feed, "_initialize_exchange_data", new_callable=AsyncMock) as mock_init:
            await self.data_feed.initialize_exchange_data()
            self.assertEqual(self.data_feed._ex_trading_pair, "CONNECTOR-SYMBOL")
            mock_init.assert_awaited_once()
            # Second call is a no-op thanks to the idempotency guard.
            await self.data_feed.initialize_exchange_data()
            mock_init.assert_awaited_once()
        connector.exchange_symbol_associated_to_pair.assert_awaited_once_with(self.trading_pair)

    @patch("os.path.exists", return_value=True)
    @patch("pandas.read_csv")
    def test_load_candles_from_csv(self, mock_read_csv, _):
        mock_read_csv.return_value = pd.DataFrame(data=self._candles_data_mock(),
                                                  columns=self.data_feed.columns)

        self.data_feed.load_candles_from_csv("/path/to/data")
        self.assertEqual(len(self.data_feed._candles), 4)

    @patch("os.path.exists", return_value=False)
    def test_load_candles_from_csv_file_not_found(self, _):
        data_path = "/path/to/data"
        expected_filename = f"candles_{self.data_feed.name}_{self.data_feed.interval}.csv"
        expected_file_path = os.path.join(data_path, expected_filename)
        expected_error_message = f"File '{expected_file_path}' does not exist."

        with self.assertRaises(FileNotFoundError) as context:
            self.data_feed.load_candles_from_csv(data_path)

        self.assertEqual(str(context.exception), expected_error_message)

    def test_check_candles_sorted_and_equidistant(self):
        not_enough_data = np.array(self._candles_data_mock()[0])
        self.assertIsNone(self.data_feed.check_candles_sorted_and_equidistant(not_enough_data))
        self.assertEqual(len(self.data_feed._candles), 0)

        correct_data = np.array(self._candles_data_mock().copy())
        self.data_feed._candles.extend(correct_data)
        self.assertIsNone(self.data_feed.check_candles_sorted_and_equidistant(correct_data))
        self.assertEqual(len(self.data_feed._candles), 4)

    def test_check_candles_sorted_and_equidistant_reset_candles_if_not_ascending(self):
        reversed_data = np.array(list(self._candles_data_mock())[::-1])
        self.data_feed._candles.extend(reversed_data)
        self.assertEqual(len(self.data_feed._candles), 4)
        self.data_feed.check_candles_sorted_and_equidistant(reversed_data)
        self.is_logged("WARNING", "Candles are not sorted by timestamp in ascending order.")
        self.assertEqual(len(self.data_feed._candles), 0)

    def test_check_candles_sorted_and_equidistant_reset_candles_if_not_equidistant(self):
        not_equidistant_data = self._candles_data_mock()
        not_equidistant_data[0][0] += 1
        not_equidistant_data = np.array(not_equidistant_data)
        self.data_feed._candles.extend(not_equidistant_data)
        self.assertEqual(len(self.data_feed._candles), 4)
        self.data_feed.check_candles_sorted_and_equidistant(not_equidistant_data)
        self.is_logged("WARNING", "Candles are malformed. Restarting...")
        self.assertEqual(len(self.data_feed._candles), 0)

    def test_check_candles_sorted_and_equidistant_invalid_type(self):
        invalid_data = self._candles_data_mock()  # This is a deque, not a NumPy array
        self.data_feed._candles.extend(invalid_data)

        with self.assertRaises(TypeError) as e:
            self.data_feed.check_candles_sorted_and_equidistant(invalid_data)
        try:
            self.assertIn("sequence index must be integer, not 'tuple'", str(e.exception))
        except AssertionError:
            self.assertIn("list indices must be integers or slices, not tuple", str(e.exception))

    def test_check_candles_sorted_and_equidistant_numpy_array(self):
        # Convert the deque to a NumPy array for valid input
        valid_data_np = np.array(self._candles_data_mock())
        self.data_feed._candles.extend(valid_data_np)
        self.assertIsNone(self.data_feed.check_candles_sorted_and_equidistant(valid_data_np))
        self.assertEqual(len(self.data_feed._candles), 4)

    def test_reset_candles(self):
        self.data_feed._candles.extend(self._candles_data_mock())
        self.data_feed._ws_candle_available.set()
        self.assertEqual(self.data_feed._ws_candle_available.is_set(), True)
        self.assertEqual(len(self.data_feed._candles), 4)
        self.data_feed._reset_candles()
        self.assertEqual(len(self.data_feed._candles), 0)
        self.assertEqual(self.data_feed._ws_candle_available.is_set(), False)

    def test_ensure_timestamp_in_seconds(self):
        self.assertEqual(self.data_feed.ensure_timestamp_in_seconds(1622505600), 1622505600)
        self.assertEqual(self.data_feed.ensure_timestamp_in_seconds(1622505600000), 1622505600)
        self.assertEqual(self.data_feed.ensure_timestamp_in_seconds(1622505600000000), 1622505600)

        with self.assertRaises(ValueError):
            self.data_feed.ensure_timestamp_in_seconds(162250)

    @aioresponses()
    async def test_fetch_candles(self, mock_api):
        regex_url = re.compile(f"^{self.data_feed.candles_url}".replace(".", r"\.").replace("?", r"\?"))
        data_mock = self.get_candles_rest_data_mock()
        mock_api.get(url=regex_url, body=json.dumps(data_mock))

        resp = await self.data_feed.fetch_candles(
            start_time=int(self.start_time),
            end_time=int(self.end_time))

        self.assertEqual(resp.shape[0], len(self.get_fetch_candles_data_mock()))
        self.assertEqual(resp.shape[1], 10)

    @patch("hummingbot.data_feed.candles_feed.candles_base.CandlesBase._time")
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_listen_for_subscriptions_subscribes_to_klines(self, ws_connect_mock, mock_time: AsyncMock):
        mock_time.return_value = time.time()
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()

        result_subscribe_klines = self._success_subscription_mock()

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(result_subscribe_klines))

        self.listening_task = asyncio.create_task(self.data_feed.listen_for_subscriptions())

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value)
        await asyncio.sleep(0.1)

        sent_subscription_messages = self.mocking_assistant.json_messages_sent_through_websocket(
            websocket_mock=ws_connect_mock.return_value)

        self.assertEqual(1, len(sent_subscription_messages))
        expected_kline_subscription = self.data_feed.ws_subscription_payload()
        # this is because I couldn't find a way to mock the nonce
        if "id" in expected_kline_subscription:
            del expected_kline_subscription["id"]
        if "id" in sent_subscription_messages[0]:
            del sent_subscription_messages[0]["id"]
        self.assertEqual(expected_kline_subscription, sent_subscription_messages[0])

        self.assertTrue(self.is_logged(
            "INFO",
            "Subscribed to public klines..."
        ))

    @patch("hummingbot.data_feed.candles_feed.binance_perpetual_candles.BinancePerpetualCandles._sleep")
    @patch("aiohttp.ClientSession.ws_connect")
    async def test_listen_for_subscriptions_raises_cancel_exception(self, mock_ws, _: AsyncMock):
        mock_ws.side_effect = asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self.data_feed.listen_for_subscriptions()

    @patch("hummingbot.data_feed.candles_feed.candles_base.CandlesBase._sleep")
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_listen_for_subscriptions_logs_exception_details(self, mock_ws, sleep_mock: AsyncMock):
        mock_ws.side_effect = Exception("TEST ERROR.")
        sleep_mock.side_effect = lambda _: self._create_exception_and_unlock_test_with_event(
            asyncio.CancelledError())

        self.listening_task = asyncio.create_task(self.data_feed.listen_for_subscriptions())

        await self.resume_test_event.wait()

        self.assertTrue(
            self.is_logged(
                "ERROR",
                "Unexpected error occurred when listening to public klines. Retrying in 1 seconds..."))

    async def test_subscribe_channels_raises_cancel_exception(self):
        mock_ws = MagicMock()
        mock_ws.send.side_effect = asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self.data_feed._subscribe_channels(mock_ws)

    async def test_subscribe_channels_raises_exception_and_logs_error(self):
        mock_ws = MagicMock()
        mock_ws.send.side_effect = Exception("Test Error")

        with self.assertRaises(Exception):
            await self.data_feed._subscribe_channels(mock_ws)

        self.assertTrue(
            self.is_logged("ERROR", "Unexpected error occurred subscribing to public klines...")
        )

    @patch("hummingbot.data_feed.candles_feed.candles_base.CandlesBase.fill_historical_candles", new_callable=AsyncMock)
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_process_websocket_messages_empty_candle(self, ws_connect_mock, fill_historical_candles_mock):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()
        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(self.get_candles_ws_data_mock_1()))

        self.listening_task = asyncio.create_task(self.data_feed.listen_for_subscriptions())

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value)
        await asyncio.sleep(0.1)

        self.assertEqual(self.data_feed.candles_df.shape[0], 1)
        self.assertEqual(self.data_feed.candles_df.shape[1], 10)
        fill_historical_candles_mock.assert_called_once()

    @patch("hummingbot.data_feed.candles_feed.candles_base.CandlesBase.fill_historical_candles", new_callable=AsyncMock)
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_process_websocket_messages_duplicated_candle_not_included(self, ws_connect_mock,
                                                                             fill_historical_candles):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()
        fill_historical_candles.return_value = None

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(self.get_candles_ws_data_mock_1()))

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(self.get_candles_ws_data_mock_1()))

        self.listening_task = asyncio.create_task(self.data_feed.listen_for_subscriptions())

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value, timeout=2)
        await asyncio.sleep(0.1)

        self.assertEqual(self.data_feed.candles_df.shape[0], 1)
        self.assertEqual(self.data_feed.candles_df.shape[1], 10)

    @patch("hummingbot.data_feed.candles_feed.candles_base.CandlesBase.fill_historical_candles", new_callable=AsyncMock)
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_process_websocket_messages_with_two_valid_messages(self, ws_connect_mock, _):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(self.get_candles_ws_data_mock_1()))

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(self.get_candles_ws_data_mock_2()))

        self.listening_task = asyncio.create_task(self.data_feed.listen_for_subscriptions())

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value)
        await asyncio.sleep(0.1)

        self.assertEqual(self.data_feed.candles_df.shape[0], 2)
        self.assertEqual(self.data_feed.candles_df.shape[1], 10)

    def _create_exception_and_unlock_test_with_event(self, exception):
        self.resume_test_event.set()
        raise exception

    async def test_get_historical_candles_with_minimal_data(self):
        """Test get_historical_candles when len(candles) <= 1 or missing_records == 0"""
        from hummingbot.data_feed.candles_feed.data_types import HistoricalCandlesConfig

        # Mock the specific class's methods instead of base class
        with patch.object(self.data_feed, '_round_timestamp_to_interval_multiple', side_effect=lambda x: x), \
             patch.object(self.data_feed, 'initialize_exchange_data', new_callable=AsyncMock), \
             patch.object(self.data_feed, 'fetch_candles', new_callable=AsyncMock) as mock_fetch_candles:

            # Mock fetch_candles to return minimal data (covers lines 176-177)
            mock_candles = np.array([[1622505600, 50000, 50100, 49900, 50050, 1000, 0, 0, 0, 0]])
            mock_fetch_candles.return_value = mock_candles

            config = HistoricalCandlesConfig(
                connector_name="test",
                trading_pair="BTC-USDT",
                interval="1m",
                start_time=1622505600,
                end_time=1622505660
            )

            result = await self.data_feed.get_historical_candles(config)

            # Verify the result DataFrame
            self.assertIsInstance(result, pd.DataFrame)
            self.assertEqual(len(result), 1)
            mock_fetch_candles.assert_called_once()

    async def test_get_historical_candles_with_time_filtering(self):
        """Test get_historical_candles time filtering (line 186)"""
        from hummingbot.data_feed.candles_feed.data_types import HistoricalCandlesConfig

        # Mock the specific class's methods instead of base class
        with patch.object(self.data_feed, '_round_timestamp_to_interval_multiple', side_effect=lambda x: x), \
             patch.object(self.data_feed, 'initialize_exchange_data', new_callable=AsyncMock), \
             patch.object(self.data_feed, 'fetch_candles', new_callable=AsyncMock) as mock_fetch_candles:

            # Mock fetch_candles to return data with timestamps outside the requested range
            mock_candles = np.array([
                [1622505500, 50000, 50100, 49900, 50050, 1000, 0, 0, 0, 0],  # Before start_time
                [1622505600, 50100, 50200, 49950, 50150, 1000, 0, 0, 0, 0],  # Within range
                [1622505660, 50150, 50250, 50000, 50200, 1000, 0, 0, 0, 0],  # Within range
                [1622505720, 50200, 50300, 50050, 50250, 1000, 0, 0, 0, 0],  # After end_time
            ])
            mock_fetch_candles.return_value = mock_candles

            config = HistoricalCandlesConfig(
                connector_name="test",
                trading_pair="BTC-USDT",
                interval="1m",
                start_time=1622505600,
                end_time=1622505660
            )

            result = await self.data_feed.get_historical_candles(config)

            # Verify time filtering (line 186): only candles within start_time and end_time should be included
            self.assertIsInstance(result, pd.DataFrame)
            self.assertEqual(len(result), 2)  # Only 2 candles within the time range
            self.assertTrue(all(result["timestamp"] >= config.start_time))
            self.assertTrue(all(result["timestamp"] <= config.end_time))

    async def test_get_historical_candles_with_zero_missing_records(self):
        from hummingbot.data_feed.candles_feed.data_types import HistoricalCandlesConfig

        # Mock the specific class's methods instead of base class
        with patch.object(self.data_feed, '_round_timestamp_to_interval_multiple', side_effect=lambda x: x), \
             patch.object(self.data_feed, 'initialize_exchange_data', new_callable=AsyncMock), \
             patch.object(self.data_feed, 'fetch_candles', new_callable=AsyncMock) as mock_fetch_candles:

            mock_candles = np.array([[1622505600, 50000, 50100, 49900, 50050, 1000, 0, 0, 0, 0]])
            mock_fetch_candles.return_value = mock_candles

            # Configure with same start and end time to get missing_records = 0
            config = HistoricalCandlesConfig(
                connector_name="test",
                trading_pair="BTC-USDT",
                interval="1m",
                start_time=1622505600,
                end_time=1622505600  # Same as start_time
            )
            result = await self.data_feed.get_historical_candles(config)
            self.assertIsInstance(result, pd.DataFrame)
            mock_fetch_candles.assert_called_once()

    async def test_get_historical_candles_deduplicates_boundary_candle(self):
        """Pagination landing exactly on the start boundary must not duplicate the boundary candle."""
        from hummingbot.data_feed.candles_feed.data_types import HistoricalCandlesConfig

        with patch.object(self.data_feed, '_round_timestamp_to_interval_multiple', side_effect=lambda x: x), \
             patch.object(self.data_feed, 'initialize_exchange_data', new_callable=AsyncMock), \
             patch.object(self.data_feed, 'fetch_candles', new_callable=AsyncMock) as mock_fetch_candles:

            interval_s = self.data_feed.interval_in_seconds
            start_ts = 1622505600
            first_page = np.array([
                [start_ts + i * interval_s, 50000, 50100, 49900, 50050, 1000, 0, 0, 0, 0]
                for i in range(3)
            ])
            # The final missing_records == 0 iteration re-fetches the boundary candle
            boundary_page = first_page[:1]
            mock_fetch_candles.side_effect = [first_page, boundary_page]

            config = HistoricalCandlesConfig(
                connector_name="test",
                trading_pair="BTC-USDT",
                interval=self.interval,
                start_time=start_ts,
                end_time=start_ts + 2 * interval_s
            )
            result = await self.data_feed.get_historical_candles(config)

            self.assertEqual(mock_fetch_candles.call_count, 2)
            self.assertEqual(len(result), 3)
            self.assertEqual(result["timestamp"].duplicated().sum(), 0)

    async def test_stop_network_cancels_fill_candles_task(self):
        """Test that stop_network cancels _fill_candles_task when it exists (lines 83-85)"""
        # Skip for subclasses that override stop_network (e.g. BtcMarketsSpotCandles)
        if type(self.data_feed).stop_network is not CandlesBase.stop_network:
            return
        mock_task = MagicMock()
        self.data_feed._fill_candles_task = mock_task
        self.data_feed._listen_candles_task = None

        await self.data_feed.stop_network()

        mock_task.cancel.assert_called_once()
        self.assertIsNone(self.data_feed._fill_candles_task)

    async def test_fill_historical_candles_skips_when_candles_empty(self):
        """Test that fill_historical_candles continues when _candles is empty (lines 333-334)"""
        self.data_feed._candles = deque(maxlen=4)
        self.data_feed._ws_candle_available = asyncio.Event()
        self.data_feed._ws_candle_available.set()

        # First call: candles empty -> ready is False, hits continue (lines 333-334)
        # Second call: we add candles -> ready becomes True, exits loop
        call_count = 0

        def mock_ready(self_inner):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return False  # First check: not ready, enter loop
            # After the continue, add candles and return True to exit
            return True

        with patch.object(type(self.data_feed), 'ready', new_callable=lambda: property(mock_ready)):
            with patch.object(self.data_feed, 'check_candles_sorted_and_equidistant'):
                await asyncio.wait_for(self.data_feed.fill_historical_candles(), timeout=5)

    def _candle_at(self, timestamp):
        return [float(timestamp)] + [1.0] * (len(self.data_feed.columns) - 1)

    async def _fill_historical_candles(self, listed_candles, empty_answers=(), last_candle_included=True, missing=()):
        """
        Fills a feed of 10 candles that has the live one, from a market with that many candles before it.
        :param listed_candles: how many candles older than the live one the market has
        :param empty_answers: numbers of the requests, from 1, that come back without any candle
        :param last_candle_included: whether an answer has the candle at the end time of the request
        :param missing: which candles the exchange does not have, counted back from the live one
        :return: how many requests were sent
        """
        step = self.data_feed.interval_in_seconds
        live = 1_700_000_000 // step * step
        requests = 0

        async def fetch_candles(start_time=None, end_time=None, limit=None):
            nonlocal requests
            requests += 1
            if requests > 20:
                raise asyncio.CancelledError
            first = max(live - listed_candles * step, end_time - 4 * step)
            end = int(end_time) + last_candle_included
            timestamps = [] if requests in empty_answers else range(int(first), end, step)
            return np.array([self._candle_at(timestamp) for timestamp in timestamps
                             if (live - timestamp) // step not in missing]).reshape(-1, 10)

        self.data_feed._candles = deque([np.array(self._candle_at(live))], maxlen=10)
        self.data_feed._ws_candle_available = asyncio.Event()
        self.data_feed._ws_candle_available.set()
        with patch.object(self.data_feed, "fetch_candles", side_effect=fetch_candles), \
                patch.object(self.data_feed, "_sleep", new_callable=AsyncMock) as sleep_mock:
            await self.data_feed.fill_historical_candles()
        self.pauses = [call.args[0] for call in sleep_mock.await_args_list]
        expected = [live - i * step for i in range(listed_candles + 1) if i not in missing][:10]
        self.assertEqual(expected[::-1], [candle[0] for candle in self.data_feed._candles])
        return requests

    async def test_fill_historical_candles_stops_at_the_beginning_of_a_young_market(self):
        # Skip for subclasses that fill the candles in their own way (e.g. BtcMarketsSpotCandles)
        if type(self.data_feed).fill_historical_candles is not CandlesBase.fill_historical_candles:
            return
        for last_candle_included in (True, False):
            requests = await self._fill_historical_candles(listed_candles=6, last_candle_included=last_candle_included)

            self.assertEqual(7, len(self.data_feed._candles))
            self.assertTrue(self.data_feed.ready)
            # Two pages with older candles, one without, and the first candle once more
            self.assertEqual(4, requests)
            self.assertEqual([], self.pauses)

            self.data_feed._reset_candles()
            self.assertFalse(self.data_feed.ready)

    async def test_fill_historical_candles_asks_again_after_an_answer_without_candles(self):
        if type(self.data_feed).fill_historical_candles is not CandlesBase.fill_historical_candles:
            return
        requests = await self._fill_historical_candles(listed_candles=100, empty_answers=(1, 2, 3, 4, 6, 7))

        self.assertEqual(10, len(self.data_feed._candles))
        self.assertTrue(self.data_feed.ready)
        self.assertEqual(9, requests)
        self.assertEqual([1.0, 2.0, 1.0], self.pauses)

    async def test_fill_historical_candles_keeps_the_candles_of_a_young_market_with_a_hole(self):
        if type(self.data_feed).fill_historical_candles is not CandlesBase.fill_historical_candles:
            return
        await self._fill_historical_candles(listed_candles=6, missing=(3,))

        self.assertEqual(6, len(self.data_feed._candles))
        self.assertTrue(self.data_feed.ready)

    async def test_fill_historical_candles_is_not_ready_when_the_candles_were_reset_meanwhile(self):
        if type(self.data_feed).fill_historical_candles is not CandlesBase.fill_historical_candles:
            return
        live = 1_700_000_000 // self.data_feed.interval_in_seconds * self.data_feed.interval_in_seconds
        self.data_feed._candles = deque([np.array(self._candle_at(live))], maxlen=10)

        async def fetch_candles(**kwargs):
            self.data_feed._reset_candles()
            return np.array([self._candle_at(live)])

        with patch.object(self.data_feed, "fetch_candles", side_effect=fetch_candles):
            self.assertEqual(0, len(await self.data_feed._fetch_candles_before_the_oldest()))
        self.assertFalse(self.data_feed.ready)

    async def test_fill_historical_candles_keeps_the_candles_after_a_time_without_candles(self):
        if type(self.data_feed).fill_historical_candles is not CandlesBase.fill_historical_candles:
            return
        step = self.data_feed.interval_in_seconds
        live = 1_700_000_000 // step * step
        # An old market without trades, and so without candles, from the 8th to the 29th candle before the live one
        listed = [live - i * step for i in range(100, -1, -1) if not 8 <= i <= 29]

        for refuses_a_whole_page in (False, True):
            requests = 0

            async def fetch_candles(start_time=None, end_time=None, limit=None):
                nonlocal requests
                requests += 1
                if requests > 10:
                    raise asyncio.CancelledError
                if refuses_a_whole_page and limit > 10:
                    raise ValueError("further back than the exchange keeps candles")
                return np.array([self._candle_at(timestamp) for timestamp in listed
                                 if end_time - limit * step <= timestamp <= end_time]).reshape(-1, 10)

            self.data_feed._historical_candles_exhausted = False
            self.data_feed._candles = deque([np.array(self._candle_at(live))], maxlen=10)
            self.data_feed._ws_candle_available = asyncio.Event()
            self.data_feed._ws_candle_available.set()
            with patch.object(self.data_feed, "fetch_candles", side_effect=fetch_candles), \
                    patch.object(self.data_feed, "_sleep", new_callable=AsyncMock) as sleep_mock:
                if refuses_a_whole_page:
                    # The gap is longer than what the feed can ask for, so it looks like the beginning of the market
                    await self.data_feed.fill_historical_candles()
                else:
                    with self.assertRaises(asyncio.CancelledError):
                        await self.data_feed.fill_historical_candles()

            self.assertEqual(listed[-8:], [candle[0] for candle in self.data_feed._candles])
            self.assertEqual(refuses_a_whole_page, self.data_feed.ready)
            self.assertEqual([] if refuses_a_whole_page else [1.0, 2.0, 4.0, 8.0],
                             [call.args[0] for call in sleep_mock.await_args_list])


class CandlesBaseUnsupportedIntervalTest(IsolatedAsyncioWrapperTestCase):
    """An interval the feed does not serve is refused by name.

    ``CandlesBase.__init__`` used to log the problem and then ``raise`` with no
    active exception, so every caller saw ``RuntimeError: No active exception to
    re-raise`` — a message that names neither the interval nor the alternatives.
    """

    def test_an_unsupported_interval_names_the_interval_and_the_options(self):
        with self.assertRaises(ValueError) as ctx:
            BinanceSpotCandles(trading_pair="BTC-USDT", interval="7s", max_records=10)

        message = str(ctx.exception)
        self.assertIn("7s", message)
        self.assertIn("1m", message)
        self.assertIn("BinanceSpotCandles", message)

    def test_a_supported_interval_still_constructs(self):
        feed = BinanceSpotCandles(trading_pair="BTC-USDT", interval="1m", max_records=10)
        self.assertEqual("1m", feed.interval)
