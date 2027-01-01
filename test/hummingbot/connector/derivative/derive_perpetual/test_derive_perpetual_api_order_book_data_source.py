import asyncio
import json
import re
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from typing import Dict
from unittest.mock import AsyncMock, MagicMock, patch

from aioresponses import aioresponses
from bidict import bidict

import hummingbot.connector.derivative.derive_perpetual.derive_perpetual_constants as CONSTANTS
import hummingbot.connector.derivative.derive_perpetual.derive_perpetual_web_utils as web_utils
from hummingbot.client.config.client_config_map import ClientConfigMap
from hummingbot.client.config.config_helpers import ClientConfigAdapter
from hummingbot.connector.derivative.derive_perpetual.derive_perpetual_api_order_book_data_source import (
    DerivePerpetualAPIOrderBookDataSource,
)
from hummingbot.connector.derivative.derive_perpetual.derive_perpetual_derivative import DerivePerpetualDerivative
from hummingbot.connector.test_support.network_mocking_assistant import NetworkMockingAssistant
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from hummingbot.core.data_type.order_book import OrderBook
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType


class DeriveAPIOrderBookDataSourceTests(IsolatedAsyncioWrapperTestCase):
    # logging.Level required to receive logs from the data source logger
    level = 0

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.base_asset = "BTC"
        cls.quote_asset = "USDC"
        cls.trading_pair = f"{cls.base_asset}-{cls.quote_asset}"
        cls._snapshot_messages = {}
        cls.ex_trading_pair = f"{cls.base_asset}-PERP"

    def setUp(self) -> None:
        super().setUp()
        self.log_records = []
        self.listening_task = None

        client_config_map = ClientConfigAdapter(ClientConfigMap())
        self.connector = DerivePerpetualDerivative(
            client_config_map,
            derive_perpetual_wallet_address="testkey",
            session_private_key="13e56ca9cceebf1f33065c2c5376ab38570a114bc1b003b60d838f92be9d7930",  # noqa: mock
            subacct_id="45686",
            trading_pairs=[self.trading_pair],
        )
        self.data_source = DerivePerpetualAPIOrderBookDataSource(
            trading_pairs=[self.trading_pair],
            connector=self.connector,
            api_factory=self.connector._web_assistants_factory,
        )

        self._original_full_order_book_reset_time = self.data_source.FULL_ORDER_BOOK_RESET_DELTA_SECONDS
        self.data_source.FULL_ORDER_BOOK_RESET_DELTA_SECONDS = -1

        self.data_source.logger().setLevel(1)
        self.data_source.logger().addHandler(self)

        self.connector._set_trading_pair_symbol_map(
            bidict({f"{self.base_asset}-PERP": self.trading_pair}))

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mocking_assistant = NetworkMockingAssistant()
        self.resume_test_event = asyncio.Event()

    def tearDown(self) -> None:
        self.listening_task and self.listening_task.cancel()
        self.data_source.FULL_ORDER_BOOK_RESET_DELTA_SECONDS = self._original_full_order_book_reset_time
        super().tearDown()

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, log_level: str, message: str) -> bool:
        return any(record.levelname == log_level and record.getMessage() == message
                   for record in self.log_records)

    def _create_exception_and_unlock_test_with_event(self, exception):
        self.resume_test_event.set()
        raise exception

    def resume_test_callback(self, *_, **__):
        self.resume_test_event.set()
        return None

    @patch("hummingbot.connector.derivative.derive_perpetual.derive_perpetual_api_order_book_data_source"
           ".DerivePerpetualAPIOrderBookDataSource._request_order_book_snapshot", new_callable=AsyncMock)
    async def test_get_new_order_book_successful(self, mock_snapshot):
        # Mock the snapshot response
        mock_snapshot.return_value = {
            "params": {
                "data": {
                    "instrument_name": f"{self.base_asset}-PERP",
                    "publish_id": 12345,
                    "bids": [["100.0", "1.5"], ["99.0", "2.0"]],
                    "asks": [["101.0", "1.5"], ["102.0", "2.0"]],
                    "timestamp": 1737885894000
                }
            }
        }

        order_book: OrderBook = await self.data_source.get_new_order_book(self.trading_pair)

        expected_update_id = 12345

        self.assertEqual(expected_update_id, order_book.snapshot_uid)
        bids = list(order_book.bid_entries())
        asks = list(order_book.ask_entries())
        self.assertEqual(2, len(bids))
        self.assertEqual(2, len(asks))
        self.assertEqual(100.0, bids[0].price)
        self.assertEqual(1.5, bids[0].amount)
        self.assertEqual(101.0, asks[0].price)
        self.assertEqual(1.5, asks[0].amount)

    def _trade_update_event(self):
        resp = {"params": {
            'channel': f'trades.{self.base_asset}-PERP',
            'data': [
                {
                    'trade_id': '5f249af2-2a84-47b2-946e-2552f886f0a8',  # noqa: mock
                    'instrument_name': f'{self.base_asset}-PERP', 'timestamp': 1737810932869,
                    'trade_price': '1.6682', 'trade_amount': '20', 'mark_price': '1.667960602579197952',
                    'index_price': '1.667960602579197952', 'direction': 'sell', 'quote_id': None
                }
            ]
        }}
        return resp

    def get_ws_snapshot_msg(self) -> Dict:
        return {"params": {
            'channel': f'orderbook.{self.base_asset}-PERP.1.100',
            'data': {
                'timestamp': 1700687397643, 'instrument_name': f'{self.base_asset}-PERP', 'publish_id': 2865914,
                'bids': [['1.6679', '2157.37'], ['1.6636', '2876.75'], ['1.51', '1']],
                'asks': [['1.6693', '2157.56'], ['1.6736', '2876.32'], ['2.65', '8.93'], ['2.75', '8.97']]
            }
        }}

    def get_ws_diff_msg(self) -> Dict:
        return {"params": {
            'channel': f'orderbook.{self.base_asset}-PERP.1.100',
            'data': {
                'timestamp': 1700687397643, 'instrument_name': f'{self.base_asset}-PERP', 'publish_id': 2865914,
                'bids': [['1.6679', '2157.37'], ['1.6636', '2876.75'], ['1.51', '1']],
                'asks': [['1.6693', '2157.56'], ['1.6736', '2876.32'], ['2.65', '8.93'], ['2.75', '8.97']]
            }
        }}

    def get_ws_diff_msg_2(self) -> Dict:
        return {
            'channel': f'orderbook.{self.base_asset}-PERP.1.100',
            'data': {
                'timestamp': 1700687397643, 'instrument_name': f'{self.base_asset}-PERP', 'publish_id': 2865914,
                'bids': [['1.6679', '2157.37'], ['1.6636', '2876.75'], ['1.51', '1']],
                'asks': [['1.6693', '2157.56'], ['1.6736', '2876.32'], ['2.65', '8.93'], ['2.75', '8.97']]
            }
        }

    def get_ws_funding_info_msg(self) -> Dict:
        return {
            "params": {
                "channel": f"ticker_slim.{self.base_asset}-PERP.1000",
                "data": {
                    "instrument_name": f"{self.base_asset}-PERP",
                    "params": {
                        "channel": f"ticker_slim.{self.base_asset}-PERP.1000"
                    },
                    "instrument_ticker": {
                        "I": "1.667960602579197952",
                        "M": "1.667960602579197952",
                        "f": "0.00001793"
                    }
                }
            }
        }

    def get_funding_info_rest_msg(self):
        # v3 slim ticker: index is "I", mark is "M" and the hourly funding rate is "f".
        return {
            "result": {
                "t": 1737827796000,
                "A": "2155.24", "a": "36734.0",
                "B": "2155.43", "b": "36732.0",
                "f": "0.00001793",
                "option_pricing": None,
                "I": "36717.0",
                "M": "36733.0",
                "stats": {
                    "c": "308.41", "v": "514.6", "pr": "0", "n": 7,
                    "oi": "323332.12302071627866623",
                    "h": "36796.0", "l": "36605.0", "p": "-0.071477",
                },
                "minp": "36213.0", "maxp": "37199.0",
            }
        }

    def get_trading_rule_rest_msg(self):
        return [
            {
                'instrument_type': 'perp',
                'instrument_name': f'{self.base_asset}-PERP',
                'scheduled_activation': 1728508925,
                'scheduled_deactivation': 9223372036854775807,
                'is_active': True,
                'tick_size': '0.01',
                'minimum_amount': '0.1',
                'maximum_amount': '1000',
                'amount_step': '0.01',
                'mark_price_fee_rate_cap': '0',
                'maker_fee_rate': '0.0015',
                'taker_fee_rate': '0.0015',
                'base_fee': '0.1',
                'base_currency': self.base_asset,
                'quote_currency': self.quote_asset,
                'option_details': None,
                "perp_details": {
                    "index": "BTC-USD",
                    "max_rate_per_hour": "0.004",
                    "min_rate_per_hour": "-0.004",
                    "static_interest_rate": "0.0000125",
                    "aggregate_funding": "738.587599416709606114",
                    "funding_rate": "-0.000033660522457857"
                },
                'erc20_details': None,
                'base_asset_address': '0xE201fCEfD4852f96810C069f66560dc25B2C7A55', 'base_asset_sub_id': '0', 'pro_rata_fraction': '0', 'fifo_min_allocation': '0', 'pro_rata_amount_step': '1'}
        ]

    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_listen_for_subscriptions_subscribes_to_trades_diffs_and_orderbooks(self, ws_connect_mock):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()

        result_subscribe_diffs = self.get_ws_snapshot_msg()

        self.mocking_assistant.add_websocket_aiohttp_message(
            websocket_mock=ws_connect_mock.return_value,
            message=json.dumps(result_subscribe_diffs),
        )
        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_subscriptions())

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value)

        sent_subscription_messages = self.mocking_assistant.json_messages_sent_through_websocket(
            websocket_mock=ws_connect_mock.return_value
        )
        self.assertEqual(1, len(sent_subscription_messages))
        expected_subscription_channel = "subscribe"
        expected_subscription_payload = {
            "channels": [
                f"trades.{self.ex_trading_pair.upper()}",
                f"orderbook.{self.ex_trading_pair.upper()}.1.100",
                f"ticker_slim.{self.ex_trading_pair.upper()}.1000"
            ]
        }
        self.assertEqual(expected_subscription_channel, sent_subscription_messages[0]["method"])
        self.assertEqual(expected_subscription_payload, sent_subscription_messages[0]["params"])

        self.assertTrue(
            self._is_logged("INFO", "Subscribed to public order book, trade channels...")
        )

    @patch("hummingbot.core.data_type.order_book_tracker_data_source.OrderBookTrackerDataSource._sleep")
    @patch("aiohttp.ClientSession.ws_connect")
    async def test_listen_for_subscriptions_raises_cancel_exception(self, mock_ws, _: AsyncMock):
        mock_ws.side_effect = asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.listen_for_subscriptions()

    @patch("hummingbot.core.data_type.order_book_tracker_data_source.OrderBookTrackerDataSource._sleep")
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_listen_for_subscriptions_logs_exception_details(self, mock_ws, sleep_mock):
        mock_ws.side_effect = Exception("TEST ERROR.")
        sleep_mock.side_effect = lambda _: self._create_exception_and_unlock_test_with_event(asyncio.CancelledError())

        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_subscriptions())

        await self.resume_test_event.wait()

        self.assertTrue(
            self._is_logged(
                "ERROR",
                "Unexpected error occurred when listening to order book streams. Retrying in 5 seconds..."
            )
        )

    async def test_subscribe_to_channels_raises_cancel_exception(self):
        await self._simulate_trading_rules_initialized()
        mock_ws = MagicMock()
        mock_ws.send.side_effect = asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self.data_source._subscribe_channels(mock_ws)

    async def test_subscribe_to_channels_raises_exception_and_logs_error(self):
        mock_ws = MagicMock()
        mock_ws.send.side_effect = Exception("Test Error")

        with self.assertRaises(Exception):
            await self.data_source._subscribe_channels(mock_ws)

        self.assertTrue(
            self._is_logged("ERROR", "Unexpected error occurred subscribing to order book data streams.")
        )

    async def test_channel_originating_message_returns_correct(self):
        event_type = self.get_ws_snapshot_msg()
        event_message = self.data_source._channel_originating_message(event_type)
        self.assertEqual(self.data_source._snapshot_messages_queue_key, event_message)

        event_type = self._trade_update_event()
        event_message = self.data_source._channel_originating_message(event_type)
        self.assertEqual(self.data_source._trade_messages_queue_key, event_message)

    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    @aioresponses()
    async def test_listen_for_subscriptions_successful(self, mock_ws, mock_api):
        # The snapshot listener has to read its queue here, which the fixture's -1 would skip.
        self.data_source.FULL_ORDER_BOOK_RESET_DELTA_SECONDS = self._original_full_order_book_reset_time
        # Mock REST API for funding info polling
        endpoint = CONSTANTS.TICKER_PRICE_CHANGE_PATH_URL
        url = web_utils.public_rest_url(endpoint)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        resp = self.get_funding_info_rest_msg()
        mock_api.post(regex_url, body=json.dumps(resp))

        msg_queue_snapshots: asyncio.Queue = asyncio.Queue()
        msg_queue_trades: asyncio.Queue = asyncio.Queue()
        msg_queue_funding_info: asyncio.Queue = asyncio.Queue()
        mock_ws.return_value = self.mocking_assistant.create_websocket_mock()
        mock_ws.close.return_value = None

        self.mocking_assistant.add_websocket_aiohttp_message(
            mock_ws.return_value, json.dumps(self.get_ws_snapshot_msg())
        )
        self.mocking_assistant.add_websocket_aiohttp_message(
            mock_ws.return_value, json.dumps(self._trade_update_event())
        )
        self.mocking_assistant.add_websocket_aiohttp_message(
            mock_ws.return_value, json.dumps(self.get_ws_funding_info_msg())
        )

        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_subscriptions())
        self.listening_task_diffs = self.local_event_loop.create_task(
            self.data_source.listen_for_order_book_snapshots(self.local_event_loop, msg_queue_snapshots)
        )
        self.listening_task_trades = self.local_event_loop.create_task(
            self.data_source.listen_for_trades(self.local_event_loop, msg_queue_trades)
        )

        self.listening_task_funding_info = self.local_event_loop.create_task(
            self.data_source.listen_for_funding_info(msg_queue_funding_info)
        )

        result: OrderBookMessage = await msg_queue_snapshots.get()
        self.assertIsInstance(result, OrderBookMessage)
        self.data_source._snapshot_messages[self.trading_pair] = result

        self.assertEqual(OrderBookMessageType.SNAPSHOT, result.type)
        self.assertTrue(result.has_update_id)
        self.assertEqual(self.trading_pair, result.content["trading_pair"])
        self.assertEqual(3, len(result.content["bids"]))
        self.assertEqual(4, len(result.content["asks"]))

        result: OrderBookMessage = await msg_queue_trades.get()
        self.assertIsInstance(result, OrderBookMessage)
        self.assertEqual(OrderBookMessageType.TRADE, result.type)
        self.assertTrue(result.has_trade_id)
        self.assertEqual(result.trade_id, "5f249af2-2a84-47b2-946e-2552f886f0a8")
        self.assertEqual(self.trading_pair, result.content["trading_pair"])

        result_funding_info: FundingInfoUpdate = await msg_queue_funding_info.get()
        self.assertIsInstance(result_funding_info, FundingInfoUpdate)
        self.assertEqual(self.trading_pair, result_funding_info.trading_pair)
        self.assertEqual(Decimal("0.00001793"), result_funding_info.rate)
        self.assertIsInstance(result_funding_info.rate, Decimal)

        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(mock_ws.return_value)

    async def test_listen_for_trades_cancelled_when_listening(self):
        mock_queue = MagicMock()
        mock_queue.get.side_effect = asyncio.CancelledError()
        self.data_source._message_queue[self.data_source._trade_messages_queue_key] = mock_queue

        msg_queue: asyncio.Queue = asyncio.Queue()

        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.listen_for_trades(self.local_event_loop, msg_queue)

    async def test_listen_for_trades_logs_exception(self):
        incomplete_resp = {
            "error": 0,
            "message": "",
            "data": [
                {
                    "created_at": 1642994704633,
                    "trade_id": 1005483402,
                    "instrument_id": "BTC-USDC",
                    "qty": "1.00000000",
                    "side": "sell",
                    "sigma": "0.00000000",
                    "index_price": "2447.79750000",
                    "underlying_price": "0.00000000",
                    "is_block_trade": False
                },
                {
                    "created_at": 1642994704241,
                    "trade_id": 1005483400,
                    "instrument_id": "BTC-USDC",
                    "qty": "1.00000000",
                    "side": "sell",
                    "sigma": "0.00000000",
                    "index_price": "2447.79750000",
                    "underlying_price": "0.00000000",
                    "is_block_trade": False
                }
            ]
        }

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [incomplete_resp, asyncio.CancelledError()]
        self.data_source._message_queue[self.data_source._trade_messages_queue_key] = mock_queue

        msg_queue: asyncio.Queue = asyncio.Queue()

        try:
            await self.data_source.listen_for_trades(self.local_event_loop, msg_queue)
        except asyncio.CancelledError:
            pass

        self.assertTrue(
            self._is_logged("ERROR", "Unexpected error when processing public trade updates from exchange"))

    async def test_listen_for_trades_successful(self):
        await self._simulate_trading_rules_initialized()

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [self._trade_update_event(), asyncio.CancelledError()]
        self.data_source._message_queue[self.data_source._trade_messages_queue_key] = mock_queue

        msg_queue: asyncio.Queue = asyncio.Queue()

        self.listening_task = self.local_event_loop.create_task(
            self.data_source.listen_for_trades(self.local_event_loop, msg_queue))

        msg: OrderBookMessage = await (msg_queue.get())

        self.assertEqual("5f249af2-2a84-47b2-946e-2552f886f0a8", msg.trade_id)

    @aioresponses()
    async def test_get_funding_info(self, mock_api):
        endpoint = CONSTANTS.TICKER_PRICE_CHANGE_PATH_URL
        url = web_utils.public_rest_url(endpoint)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        resp = self.get_funding_info_rest_msg()
        mock_api.post(regex_url, body=json.dumps(resp))

        funding_info: FundingInfo = await self.data_source.get_funding_info(self.trading_pair)
        msg_result = resp

        self.assertEqual(self.trading_pair, funding_info.trading_pair)
        # v3 slim ticker: index "I", mark "M", hourly funding rate "f".
        self.assertEqual(Decimal(str(msg_result["result"]["f"])), funding_info.rate)
        self.assertEqual(Decimal(str(msg_result["result"]["I"])), funding_info.index_price)
        self.assertEqual(Decimal(str(msg_result["result"]["M"])), funding_info.mark_price)

    @aioresponses()
    async def test_funding_interval_is_one_hour_and_is_kept_after_a_websocket_update(self, mock_api):
        endpoint = CONSTANTS.TICKER_PRICE_CHANGE_PATH_URL
        url = web_utils.public_rest_url(endpoint)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.post(regex_url, body=json.dumps(self.get_funding_info_rest_msg()))

        funding_info: FundingInfo = await self.data_source.get_funding_info(self.trading_pair)

        self.assertEqual(1, funding_info.funding_interval_hours)

        # the ticker stream does not carry the interval
        await self._simulate_trading_rules_initialized()
        ws_message = self.get_ws_funding_info_msg()
        ws_message["params"]["data"]["instrument_ticker"]["f"] = "0.00002"
        output_queue = asyncio.Queue()
        await self.data_source._parse_funding_info_message(ws_message, output_queue)
        funding_info.update(output_queue.get_nowait())

        self.assertEqual(Decimal("0.00002"), funding_info.rate)
        self.assertEqual(1, funding_info.funding_interval_hours)

    async def _simulate_trading_rules_initialized(self):
        mocked_response = self.get_trading_rule_rest_msg()
        self.connector._initialize_trading_pair_symbols_from_exchange_info(mocked_response)
        self.connector._instrument_ticker = mocked_response
        min_order_size = mocked_response[0]["minimum_amount"]
        min_price_increment = mocked_response[0]["tick_size"]
        min_base_amount_increment = mocked_response[0]["amount_step"]
        self.connector._trading_rules = {
            self.trading_pair: TradingRule(
                trading_pair=self.trading_pair,
                min_order_size=Decimal(str(min_order_size)),
                min_price_increment=Decimal(str(min_price_increment)),
                min_base_amount_increment=Decimal(str(min_base_amount_increment)),
            )
        }

    async def test_listen_for_funding_info_cancelled_error_raised(self):
        """Test that listen_for_funding_info raises CancelledError properly"""
        mock_queue = MagicMock()
        mock_queue.get.side_effect = asyncio.CancelledError()
        self.data_source._message_queue[self.data_source._funding_info_messages_queue_key] = mock_queue

        output_queue: asyncio.Queue = asyncio.Queue()
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.listen_for_funding_info(output_queue)

    async def test_listen_for_funding_info_logs_exception(self):
        """Test that listen_for_funding_info logs exceptions properly"""
        await self._simulate_trading_rules_initialized()

        # Create an invalid message that will cause parsing error
        invalid_message = {"invalid": "data"}

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [invalid_message, asyncio.CancelledError()]
        self.data_source._message_queue[self.data_source._funding_info_messages_queue_key] = mock_queue

        msg_queue: asyncio.Queue = asyncio.Queue()

        try:
            await self.data_source.listen_for_funding_info(msg_queue)
        except asyncio.CancelledError:
            pass

        self.assertTrue(
            self._is_logged("ERROR", "Unexpected error when processing public funding info updates from exchange"))

    async def test_listen_for_funding_info_successful(self):
        """Test that listen_for_funding_info processes WebSocket messages successfully"""
        await self._simulate_trading_rules_initialized()

        # Mock WebSocket funding info message
        funding_info_message = self.get_ws_funding_info_msg()

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [funding_info_message, asyncio.CancelledError()]
        self.data_source._message_queue[self.data_source._funding_info_messages_queue_key] = mock_queue

        msg_queue: asyncio.Queue = asyncio.Queue()

        try:
            await self.data_source.listen_for_funding_info(msg_queue)
        except asyncio.CancelledError:
            pass

        self.assertEqual(1, msg_queue.qsize())
        msg: FundingInfoUpdate = msg_queue.get_nowait()

        self.assertEqual(self.trading_pair, msg.trading_pair)
        expected_index_price = Decimal('1.667960602579197952')
        self.assertEqual(expected_index_price, msg.index_price)
        expected_mark_price = Decimal('1.667960602579197952')
        self.assertEqual(expected_mark_price, msg.mark_price)
        self.assertIsNotNone(msg.next_funding_utc_timestamp)
        expected_rate = Decimal('0.00001793')
        self.assertEqual(expected_rate, msg.rate)

    async def test_request_snapshot_with_cached(self):
        """Lines 136-141: Return cached snapshot"""
        await self._simulate_trading_rules_initialized()
        snapshot_msg = OrderBookMessage(OrderBookMessageType.SNAPSHOT, {
            "trading_pair": self.trading_pair,
            "update_id": 99999,
            "bids": [["100.0", "1.5"]],
            "asks": [["101.0", "1.5"]],
        }, timestamp=1737885894.0)
        self.data_source._snapshot_messages[self.trading_pair] = snapshot_msg
        result = await self.data_source._request_order_book_snapshot(self.trading_pair)
        self.assertEqual(99999, result["params"]["data"]["publish_id"])

    async def test_first_snapshot_request_is_answered_by_the_snapshot_listener(self):
        """
        The first book for a pair comes from the listener, the only reader of the snapshot queue.
        The request used to read that queue as well, giving up its place in line every second, and
        on a channel that publishes once a second the listener took every message: the request
        failed after 100 attempts while the book it was waiting for sat in the cache.
        """
        await self._simulate_trading_rules_initialized()
        # The fixture's -1 sends the listener straight to its silent-channel branch; this is about
        # the ordinary one, where it reads the queue.
        self.data_source.FULL_ORDER_BOOK_RESET_DELTA_SECONDS = self._original_full_order_book_reset_time
        queue = self.data_source._message_queue[self.data_source._snapshot_messages_queue_key]
        forwarded = asyncio.Queue()
        request = asyncio.create_task(self.data_source._request_order_book_snapshot(self.trading_pair))
        listener = asyncio.create_task(
            self.data_source.listen_for_order_book_snapshots(asyncio.get_running_loop(), forwarded)
        )
        await asyncio.sleep(0)
        frame = self.get_ws_snapshot_msg()
        queue.put_nowait(frame)

        try:
            result = await asyncio.wait_for(request, timeout=1)
        finally:
            listener.cancel()

        self.assertEqual(frame["params"]["data"]["publish_id"], result["params"]["data"]["publish_id"])
        # The listener read the frame, so the order book tracker was given it too.
        self.assertEqual(1, forwarded.qsize())
        self.assertEqual(0, queue.qsize())

    async def test_first_snapshot_request_leaves_the_queue_to_the_listener(self):
        await self._simulate_trading_rules_initialized()
        queue = self.data_source._message_queue[self.data_source._snapshot_messages_queue_key]
        queue.put_nowait(self.get_ws_snapshot_msg())
        self.data_source.INITIAL_SNAPSHOT_TIMEOUT = 0.05

        # No listener is running, and the frame is not the request's to take.
        with self.assertRaises(RuntimeError) as context:
            await self.data_source._request_order_book_snapshot(self.trading_pair)

        self.assertIn(f"Failed to receive orderbook snapshot for {self.trading_pair} within", str(context.exception))
        self.assertEqual(1, queue.qsize())

    async def test_snapshot_for_another_pair_does_not_answer_the_request(self):
        await self._simulate_trading_rules_initialized()
        request = asyncio.create_task(self.data_source._request_order_book_snapshot(self.trading_pair))
        await asyncio.sleep(0)
        self.data_source._snapshot_received_event("OTHER-PAIR").set()
        await asyncio.sleep(0)
        self.assertFalse(request.done())

        frame = self.get_ws_snapshot_msg()
        await self.data_source._parse_order_book_snapshot_message(frame, asyncio.Queue())
        result = await asyncio.wait_for(request, timeout=1)
        self.assertEqual(frame["params"]["data"]["publish_id"], result["params"]["data"]["publish_id"])

    async def test_silent_channel_refresh_passes_on_cached_books_without_waiting(self):
        """
        After an hour without a message the listener calls this itself. It must not wait for a book
        there: the listener is what receives them, so it would be waiting on itself.
        """
        await self._simulate_trading_rules_initialized()
        output = asyncio.Queue()

        await asyncio.wait_for(self.data_source._request_order_book_snapshots(output), timeout=1)
        self.assertEqual(0, output.qsize())             # no pair has had a book: nothing to pass on

        frame = self.get_ws_snapshot_msg()
        await self.data_source._parse_order_book_snapshot_message(frame, asyncio.Queue())
        await asyncio.wait_for(self.data_source._request_order_book_snapshots(output), timeout=1)
        self.assertEqual(1, output.qsize())
        self.assertEqual(frame["params"]["data"]["publish_id"], output.get_nowait().update_id)

    async def test_parse_funding_info_message(self):
        """Lines 242,245-246,248-250: Test _parse_funding_info_message"""
        await self._simulate_trading_rules_initialized()
        output_queue = asyncio.Queue()
        raw_message = {
            "params": {
                "channel": f"ticker_slim.{self.base_asset}-PERP.1000",
                "data": {
                    "instrument_name": f"{self.base_asset}-PERP",
                    "params": {
                        "channel": f"ticker_slim.{self.base_asset}-PERP.1000"
                    },
                    "instrument_ticker": {
                        "I": "36717.0",
                        "M": "36733.0",
                        "f": "0.00001793"
                    }
                }
            }
        }

        await self.data_source._parse_funding_info_message(raw_message, output_queue)

        self.assertEqual(1, output_queue.qsize())
        funding_info: FundingInfoUpdate = await output_queue.get()
        self.assertEqual(self.trading_pair, funding_info.trading_pair)
        self.assertEqual(Decimal("36717.0"), funding_info.index_price)
        self.assertEqual(Decimal("36733.0"), funding_info.mark_price)
        self.assertEqual(Decimal("0.00001793"), funding_info.rate)

    async def test_parse_funding_info_message_wrong_pair(self):
        """Lines 247: Test _parse_funding_info_message with wrong trading pair"""
        await self._simulate_trading_rules_initialized()

        # Add ETH-PERP to symbol mapping so we can test the trading pair check
        # ETH-USDC is NOT in self._trading_pairs, so it should be filtered out
        self.connector._set_trading_pair_symbol_map(
            bidict({f"{self.base_asset}-PERP": self.trading_pair, "ETH-PERP": "ETH-USDC"})
        )

        output_queue = asyncio.Queue()
        raw_message = {
            "params": {
                "channel": "ticker_slim.ETH-PERP.1000",
                "data": {
                    "instrument_name": "ETH-PERP",
                    "params": {
                        "channel": "ticker_slim.ETH-PERP.1000"
                    },
                    "instrument_ticker": {
                        "I": "2000.0",
                        "M": "2001.0",
                        "f": "0.00001"
                    }
                }
            }
        }

        await self.data_source._parse_funding_info_message(raw_message, output_queue)

        # Should not add anything to queue for wrong trading pair
        self.assertEqual(0, output_queue.qsize())

    async def test_parse_funding_info_message_direct_fields(self):
        """Test _parse_funding_info_message with direct field format (index_price, mark_price, funding_rate)"""
        await self._simulate_trading_rules_initialized()
        output_queue = asyncio.Queue()
        raw_message = {
            "params": {
                "channel": "ticker_slim.BTC-PERP.1000",
                "data": {
                    "instrument_name": "BTC-PERP",
                    "params": {
                        "channel": "ticker_slim.BTC-PERP.1000"
                    },
                    "instrument_ticker": {
                        "I": "2000.0",
                        "M": "2001.0",
                        "f": "0.00001"
                    }
                }
            }
        }

        await self.data_source._parse_funding_info_message(raw_message, output_queue)

        self.assertEqual(1, output_queue.qsize())
        funding_info: FundingInfoUpdate = await output_queue.get()
        self.assertEqual(self.trading_pair, funding_info.trading_pair)
        self.assertEqual(Decimal("2000.0"), funding_info.index_price)
        self.assertEqual(Decimal("2001.0"), funding_info.mark_price)
        self.assertEqual(Decimal("0.00001"), funding_info.rate)

    # Dynamic subscription tests for subscribe_to_trading_pair and unsubscribe_from_trading_pair

    async def test_subscribe_to_trading_pair_successful(self):
        """Test successful subscription to a new trading pair."""
        new_pair = "ETH-USDC"
        ex_new_pair = "ETH-PERP"

        self.connector._set_trading_pair_symbol_map(
            bidict({self.ex_trading_pair: self.trading_pair, ex_new_pair: new_pair})
        )

        mock_ws = AsyncMock()
        self.data_source._ws_assistant = mock_ws

        result = await self.data_source.subscribe_to_trading_pair(new_pair)

        self.assertTrue(result)
        self.assertIn(new_pair, self.data_source._trading_pairs)
        self.assertTrue(
            self._is_logged("INFO", f"Successfully subscribed to {new_pair}")
        )

    async def test_subscribe_to_trading_pair_websocket_not_connected(self):
        """Test subscription fails when WebSocket is not connected."""
        new_pair = "ETH-USDC"
        self.data_source._ws_assistant = None

        result = await self.data_source.subscribe_to_trading_pair(new_pair)

        self.assertFalse(result)
        self.assertTrue(
            self._is_logged("WARNING", f"Cannot subscribe to {new_pair}: WebSocket connection not established.")
        )

    async def test_subscribe_to_trading_pair_raises_cancel_exception(self):
        """Test that CancelledError is properly raised during subscription."""
        new_pair = "ETH-USDC"
        ex_new_pair = "ETH-PERP"

        self.connector._set_trading_pair_symbol_map(
            bidict({self.ex_trading_pair: self.trading_pair, ex_new_pair: new_pair})
        )

        mock_ws = AsyncMock()
        mock_ws.send.side_effect = asyncio.CancelledError
        self.data_source._ws_assistant = mock_ws

        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.subscribe_to_trading_pair(new_pair)

    async def test_subscribe_to_trading_pair_raises_exception_and_logs_error(self):
        """Test that exceptions during subscription are logged and return False."""
        new_pair = "ETH-USDC"
        ex_new_pair = "ETH-PERP"

        self.connector._set_trading_pair_symbol_map(
            bidict({self.ex_trading_pair: self.trading_pair, ex_new_pair: new_pair})
        )

        mock_ws = AsyncMock()
        mock_ws.send.side_effect = Exception("Test Error")
        self.data_source._ws_assistant = mock_ws

        result = await self.data_source.subscribe_to_trading_pair(new_pair)

        self.assertFalse(result)

    async def test_unsubscribe_from_trading_pair_successful(self):
        """Test successful unsubscription from a trading pair."""
        self.assertIn(self.trading_pair, self.data_source._trading_pairs)

        mock_ws = AsyncMock()
        self.data_source._ws_assistant = mock_ws

        result = await self.data_source.unsubscribe_from_trading_pair(self.trading_pair)

        self.assertTrue(result)
        self.assertNotIn(self.trading_pair, self.data_source._trading_pairs)
        self.assertTrue(
            self._is_logged("INFO", f"Successfully unsubscribed from {self.trading_pair}")
        )

    async def test_unsubscribe_from_trading_pair_websocket_not_connected(self):
        """Test unsubscription fails when WebSocket is not connected."""
        self.data_source._ws_assistant = None

        result = await self.data_source.unsubscribe_from_trading_pair(self.trading_pair)

        self.assertFalse(result)
        self.assertTrue(
            self._is_logged("WARNING", f"Cannot unsubscribe from {self.trading_pair}: WebSocket connection not established.")
        )

    async def test_unsubscribe_from_trading_pair_raises_cancel_exception(self):
        """Test that CancelledError is properly raised during unsubscription."""
        mock_ws = AsyncMock()
        mock_ws.send.side_effect = asyncio.CancelledError
        self.data_source._ws_assistant = mock_ws

        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.unsubscribe_from_trading_pair(self.trading_pair)

    async def test_unsubscribe_from_trading_pair_raises_exception_and_logs_error(self):
        """Test that exceptions during unsubscription are logged and return False."""
        mock_ws = AsyncMock()
        mock_ws.send.side_effect = Exception("Test Error")
        self.data_source._ws_assistant = mock_ws

        result = await self.data_source.unsubscribe_from_trading_pair(self.trading_pair)

        self.assertFalse(result)
