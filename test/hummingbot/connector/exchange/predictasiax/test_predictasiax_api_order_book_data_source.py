import asyncio
import gzip
import json
import re
from collections import deque
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aioresponses import aioresponses
from bidict import bidict

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_api_order_book_data_source import (
    PredictasiaxAPIOrderBookDataSource,
    outcome_levels,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_exchange import PredictasiaxExchange
from hummingbot.connector.test_support.network_mocking_assistant import NetworkMockingAssistant
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.order_book_message import OrderBookMessageType

MARKET = "btc-200k-2026"
YES_PAIR = "BTC_200K_2026_YES-USDT"
NO_PAIR = "BTC_200K_2026_NO-USDT"
OTHER_PAIR = "OTHER_MARKET_YES-USDT"
EPOCH = 1796286334322
BOOK_URL = web_utils.market_data_url(CONSTANTS.MARKET_BOOK_PATH_URL.format(MARKET))


def snapshot(seq: int = 7, epoch: int = EPOCH, market: str = MARKET):
    return {
        "type": "book_snapshot", "channel": f"book:{market}", "market": market, "outcome": 0,
        "seq": seq, "epoch": epoch, "ts": 1796290611673, "tick": "0.01",
        "bids": [["0.07", "145"], ["0.06", "165"]],
        "asks": [["0.09", "127"], ["0.10", "117"]],
        "last_trade": {"price": "0.0800", "side": "", "size": "12", "ts": 1796289569963},
    }


def delta(seq: int, changes, market: str = MARKET):
    return {"type": "book_delta", "channel": f"book:{market}", "market": market, "outcome": 0, "seq": seq,
            "ts": 1796290612000, "changes": changes, "best_bid": "0.07", "best_ask": "0.09"}


def last_trade(side: str = "buy", price: str = "0.0900", size: str = "13", market: str = MARKET):
    return {"type": "last_trade", "channel": f"book:{market}", "market": market, "outcome": 0,
            "price": price, "size": size, "side": side, "ts": 1796290613000}


class OutcomeLevelsTests(IsolatedAsyncioWrapperTestCase):
    def test_yes_levels_are_the_consolidated_book(self):
        bids, asks = outcome_levels([["0.06", "165"], ["0.07", "145"]], [["0.10", "117"], ["0.09", "127"]], "YES")
        self.assertEqual([["0.07", "145"], ["0.06", "165"]], bids)
        self.assertEqual([["0.09", "127"], ["0.10", "117"]], asks)

    def test_no_levels_are_the_complement(self):
        bids, asks = outcome_levels([["0.07", "145"], ["0.06", "165"]], [["0.09", "127"], ["0.10", "117"]], "NO")
        self.assertEqual([["0.91", "127"], ["0.90", "117"]], bids)
        self.assertEqual([["0.93", "145"], ["0.94", "165"]], asks)

    def test_invalid_levels_are_ignored_and_removed_levels_kept(self):
        bids, asks = outcome_levels([["x", "1"], ["1.2", "3"], ["0.4", "-1"], ["0.4", "0"], ["0.3"]], None, "YES")
        self.assertEqual([["0.4", "0"]], bids)
        self.assertEqual([], asks)


class PredictasiaxAPIOrderBookDataSourceTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.mocking_assistant = NetworkMockingAssistant()
        await self.mocking_assistant.async_init()
        self.connector = PredictasiaxExchange(
            predictasiax_api_key="sk_live_test",  # noqa: mock
            trading_pairs=[YES_PAIR, NO_PAIR],
            trading_required=False,
        )
        self.data_source = PredictasiaxAPIOrderBookDataSource(
            trading_pairs=[YES_PAIR, NO_PAIR],
            connector=self.connector,
            api_factory=self.connector._web_assistants_factory,
        )
        self.data_source.logger().setLevel(1)
        self.data_source.logger().addHandler(self)
        self.connector._set_trading_pair_symbol_map(bidict({
            f"{MARKET}:YES": YES_PAIR, f"{MARKET}:NO": NO_PAIR,
            "other-market:YES": OTHER_PAIR, "other-market:NO": "OTHER_MARKET_NO-USDT",
        }))
        self.listening_task = None
        self.ws = AsyncMock()

    def tearDown(self) -> None:
        self.listening_task and self.listening_task.cancel()
        super().tearDown()

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, level: str, message: str) -> bool:
        return any(r.levelname == level and message in r.getMessage() for r in self.log_records)

    def _sent(self):
        return [c.args[0].payload for c in self.ws.send.call_args_list]

    @staticmethod
    def _drain(queue: asyncio.Queue):
        out = []
        while not queue.empty():
            out.append(queue.get_nowait())
        return out

    # ----- REST snapshot

    @aioresponses()
    async def test_order_book_snapshot(self, mock_api):
        mock_api.get(BOOK_URL, body=json.dumps(snapshot(seq=7)))
        message = await self.data_source._order_book_snapshot(NO_PAIR)
        self.assertEqual(OrderBookMessageType.SNAPSHOT, message.type)
        self.assertEqual(NO_PAIR, message.trading_pair)
        self.assertEqual(EPOCH * CONSTANTS.BOOK_EPOCH_SCALE + 7, message.update_id)
        self.assertEqual(0.91, message.bids[0].price)
        self.assertEqual(127, message.bids[0].amount)
        self.assertEqual(0.93, message.asks[0].price)

    @aioresponses()
    async def test_order_book_snapshot_unavailable(self, mock_api):
        mock_api.get(BOOK_URL, body=json.dumps({"ok": False, "error": {"code": "UNAVAILABLE"}}))
        with self.assertRaises(IOError):
            await self.data_source._order_book_snapshot(YES_PAIR)

    @aioresponses()
    async def test_get_new_order_book(self, mock_api):
        mock_api.get(BOOK_URL, body=json.dumps(snapshot()))
        order_book = await self.data_source.get_new_order_book(YES_PAIR)
        self.assertEqual(0.07, order_book.get_price(False))
        self.assertEqual(0.09, order_book.get_price(True))

    @aioresponses()
    async def test_get_last_traded_prices(self, mock_api):
        url = re.compile(r"^https://api\.predictasiax\.com/v1/markets\?")
        mock_api.get(url, body=json.dumps({"data": {"markets": [
            {"id": MARKET, "prices": {"yes": 0.08, "no": 0.92}, "status": "open"},
        ], "page": {"next_cursor": None}}}))
        prices = await self.data_source.get_last_traded_prices([YES_PAIR, NO_PAIR, OTHER_PAIR])
        self.assertEqual({YES_PAIR: 0.08, NO_PAIR: 0.92}, prices)

    # ----- subscriptions

    async def test_subscribe_channels_subscribes_each_market_once(self):
        await self.data_source._subscribe_channels(self.ws)
        self.assertEqual([
            {"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS},
            {"method": "SUBSCRIBE", "params": [f"book:{MARKET}"]},
        ], self._sent())
        self.assertTrue(self._is_logged("INFO", "Subscribed to public order book channels"))

    async def test_subscribe_channels_without_pairs(self):
        self.data_source._trading_pairs = []
        await self.data_source._subscribe_channels(self.ws)
        self.assertEqual([{"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}], self._sent())

    async def test_subscribe_channels_raises_and_logs(self):
        self.ws.send.side_effect = Exception("boom")
        with self.assertRaises(Exception):
            await self.data_source._subscribe_channels(self.ws)
        self.assertTrue(self._is_logged("ERROR", "Unexpected error occurred subscribing"))
        self.ws.send.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source._subscribe_channels(self.ws)

    async def test_subscribe_and_unsubscribe_trading_pair(self):
        await self.data_source._subscribe_channels(self.ws)
        self.ws.send.reset_mock()
        self.assertTrue(await self.data_source.subscribe_to_trading_pair(OTHER_PAIR))
        self.assertIn(OTHER_PAIR, self.data_source._trading_pairs)
        self.assertTrue(await self.data_source.subscribe_to_trading_pair("OTHER_MARKET_NO-USDT"))
        self.assertTrue(await self.data_source.subscribe_to_trading_pair(OTHER_PAIR))
        self.assertTrue(self._is_logged("WARNING", "already subscribed"))
        self.assertEqual([
            {"method": "SUBSCRIBE", "params": ["book:other-market"]},
            {"method": "BOOK_SNAPSHOT", "params": ["book:other-market"]},
        ], self._sent())

        self.ws.send.reset_mock()
        self.assertTrue(await self.data_source.unsubscribe_from_trading_pair(OTHER_PAIR))
        self.assertEqual([], self._sent())  # the NO pair of that market is still tracked
        self.assertTrue(await self.data_source.unsubscribe_from_trading_pair("OTHER_MARKET_NO-USDT"))
        self.assertEqual([{"method": "UNSUBSCRIBE", "params": ["book:other-market"]}], self._sent())
        self.assertNotIn(OTHER_PAIR, self.data_source._trading_pairs)
        self.assertTrue(await self.data_source.unsubscribe_from_trading_pair(OTHER_PAIR))
        self.assertTrue(self._is_logged("WARNING", "not subscribed"))

    async def test_subscribe_before_connection_only_tracks_the_pair(self):
        self.assertTrue(await self.data_source.subscribe_to_trading_pair(OTHER_PAIR))
        self.assertIn(OTHER_PAIR, self.data_source._trading_pairs)

    async def test_subscribe_and_unsubscribe_errors(self):
        await self.data_source._subscribe_channels(self.ws)
        self.ws.send.side_effect = Exception("boom")
        self.assertFalse(await self.data_source.subscribe_to_trading_pair(OTHER_PAIR))
        self.assertTrue(self._is_logged("ERROR", f"Error subscribing to the order book of {OTHER_PAIR}"))
        self.assertFalse(await self.data_source.unsubscribe_from_trading_pair(OTHER_PAIR))
        self.assertTrue(self._is_logged("ERROR", f"Error unsubscribing from the order book of {OTHER_PAIR}"))
        self.ws.send.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.subscribe_to_trading_pair("OTHER_MARKET_NO-USDT")
        self.data_source.add_trading_pair(OTHER_PAIR)
        self.data_source.remove_trading_pair("OTHER_MARKET_NO-USDT")
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.unsubscribe_from_trading_pair(OTHER_PAIR)

    async def test_stream_interruption_forgets_book_state(self):
        await self.data_source._subscribe_channels(self.ws)
        self.data_source._book_seq[MARKET] = (EPOCH, 3)
        await self.data_source._on_order_stream_interruption(self.ws)
        self.assertEqual({}, self.data_source._book_seq)
        self.assertIsNone(self.data_source._ws_assistant)
        self.ws.disconnect.assert_awaited()

    def test_channel_originating_message(self):
        ds = self.data_source
        self.assertEqual(ds._snapshot_messages_queue_key, ds._channel_originating_message(snapshot()))
        self.assertEqual(ds._diff_messages_queue_key, ds._channel_originating_message(delta(8, [])))
        self.assertEqual(ds._trade_messages_queue_key, ds._channel_originating_message(last_trade()))
        self.assertEqual("", ds._channel_originating_message(dict(snapshot(), outcome=1)))
        self.assertEqual("", ds._channel_originating_message({"type": "subscribed"}))
        self.assertEqual("", ds._channel_originating_message({"type": "book_error", "code": "CAPACITY"}))
        self.assertTrue(self._is_logged("ERROR", "Error in WS stream"))

    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_listen_for_subscriptions_routes_text_and_gzip_frames(self, ws_connect_mock):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()
        self.mocking_assistant.add_websocket_aiohttp_message(ws_connect_mock.return_value, json.dumps(snapshot()))
        self.mocking_assistant.add_websocket_aiohttp_message(
            ws_connect_mock.return_value,
            gzip.compress(json.dumps([delta(8, []), last_trade(), {"type": "fast_tick"}]).encode()),
            message_type=aiohttp.WSMsgType.BINARY)
        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_subscriptions())
        await self.mocking_assistant.run_until_all_aiohttp_messages_delivered(ws_connect_mock.return_value)

        sent = self.mocking_assistant.json_messages_sent_through_websocket(ws_connect_mock.return_value)
        self.assertEqual({"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}, sent[0])
        self.assertEqual({"method": "SUBSCRIBE", "params": [f"book:{MARKET}"]}, sent[1])
        queues = self.data_source._message_queue
        self.assertEqual(1, queues[self.data_source._snapshot_messages_queue_key].qsize())
        self.assertEqual(1, queues[self.data_source._diff_messages_queue_key].qsize())
        self.assertEqual(1, queues[self.data_source._trade_messages_queue_key].qsize())

    @patch.object(CONSTANTS, "WS_PING_INTERVAL", 0.05)
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_quiet_stream_sends_application_ping(self, ws_connect_mock):
        ws_connect_mock.return_value = self.mocking_assistant.create_websocket_mock()
        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_subscriptions())
        for _ in range(40):
            await asyncio.sleep(0.02)
            sent = self.mocking_assistant.json_messages_sent_through_websocket(ws_connect_mock.return_value)
            if {"type": "ping"} in sent:
                break
        self.assertIn({"type": "ping"}, sent)

    async def test_process_websocket_messages_returns_when_stream_ends(self):
        ws = MagicMock()

        async def no_messages():
            return
            yield  # pragma: no cover

        ws.iter_messages = no_messages
        await self.data_source._process_websocket_messages(ws)

    # ----- book messages

    async def test_snapshot_feeds_both_pairs(self):
        queue = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), queue)
        yes, no = self._drain(queue)
        self.assertEqual((YES_PAIR, OrderBookMessageType.SNAPSHOT), (yes.trading_pair, yes.type))
        self.assertEqual(EPOCH * CONSTANTS.BOOK_EPOCH_SCALE + 7, yes.update_id)
        self.assertEqual(0.07, yes.bids[0].price)
        self.assertEqual(0.09, yes.asks[0].price)
        self.assertEqual(NO_PAIR, no.trading_pair)
        self.assertEqual(0.91, no.bids[0].price)
        self.assertEqual(0.93, no.asks[0].price)
        self.assertEqual(1796290611.673, yes.timestamp)
        self.assertEqual((EPOCH, 7), self.data_source._book_seq[MARKET])

    async def test_snapshot_without_market_is_ignored(self):
        queue = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(dict(snapshot(), market=""), queue)
        self.assertTrue(queue.empty())

    async def test_contiguous_delta_feeds_both_pairs(self):
        queue = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), queue)
        self._drain(queue)
        await self.data_source._parse_order_book_diff_message(
            delta(8, [["bid", "0.08", "20"], ["ask", "0.09", "0"], ["x", "0.5", "1"], ["bid"]]), queue)
        yes, no = self._drain(queue)
        self.assertEqual(OrderBookMessageType.DIFF, yes.type)
        self.assertEqual(EPOCH * CONSTANTS.BOOK_EPOCH_SCALE + 8, yes.update_id)
        self.assertEqual([(0.08, 20.0)], [(r.price, r.amount) for r in yes.bids])
        self.assertEqual([(0.09, 0.0)], [(r.price, r.amount) for r in yes.asks])
        self.assertEqual([(0.91, 0.0)], [(r.price, r.amount) for r in no.bids])
        self.assertEqual([(0.92, 20.0)], [(r.price, r.amount) for r in no.asks])
        self.assertEqual((EPOCH, 8), self.data_source._book_seq[MARKET])

    async def test_delta_parsed_before_its_snapshot_is_replayed_after_it(self):
        # Snapshots and deltas are parsed by separate tasks: a delta can be parsed first.
        snapshots, diffs = asyncio.Queue(), asyncio.Queue()
        await self.data_source._parse_order_book_diff_message(delta(7, [["bid", "0.07", "1"]]), diffs)
        await self.data_source._parse_order_book_diff_message(delta(8, [["bid", "0.08", "20"]]), diffs)
        await self.data_source._parse_order_book_diff_message(delta(9, [["ask", "0.09", "0"]]), diffs)
        self.assertTrue(diffs.empty())
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), snapshots)
        self.assertEqual(2, len(self._drain(snapshots)))
        replayed = self._drain(diffs)
        self.assertEqual([EPOCH * CONSTANTS.BOOK_EPOCH_SCALE + s for s in (8, 8, 9, 9)],
                         [m.update_id for m in replayed])
        self.assertEqual((EPOCH, 9), self.data_source._book_seq[MARKET])
        self.assertNotIn(MARKET, self.data_source._pending_deltas)
        await self.data_source._parse_order_book_diff_message(delta(9, [["bid", "0.08", "20"]]), diffs)
        self.assertTrue(diffs.empty())

    async def test_held_delta_after_a_gap_requests_a_fresh_snapshot(self):
        await self.data_source._subscribe_channels(self.ws)
        self.ws.send.reset_mock()
        snapshots, diffs = asyncio.Queue(), asyncio.Queue()
        await self.data_source._parse_order_book_diff_message(delta(9, [["bid", "0.08", "20"]]), diffs)
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), snapshots)
        self.assertTrue(diffs.empty())
        self.assertNotIn(MARKET, self.data_source._book_seq)
        self.assertEqual([{"method": "BOOK_SNAPSHOT", "params": [f"book:{MARKET}"]}], self._sent())

    @patch.object(CONSTANTS, "BOOK_PENDING_DELTAS_MAX", 2)
    async def test_too_many_held_deltas_request_a_fresh_snapshot(self):
        await self.data_source._subscribe_channels(self.ws)
        self.ws.send.reset_mock()
        diffs = asyncio.Queue()
        for seq in (8, 9, 10):
            await self.data_source._parse_order_book_diff_message(delta(seq, [["bid", "0.08", "1"]]), diffs)
        self.assertNotIn(MARKET, self.data_source._pending_deltas)
        self.assertEqual([{"method": "BOOK_SNAPSHOT", "params": [f"book:{MARKET}"]}], self._sent())

    async def test_held_deltas_without_a_diff_queue_are_dropped(self):
        self.data_source._pending_deltas[MARKET] = deque([delta(8, [])])
        snapshots = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), snapshots)
        self.assertEqual((EPOCH, 7), self.data_source._book_seq[MARKET])

    async def test_stale_delta_is_ignored(self):
        queue = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), queue)
        self._drain(queue)
        await self.data_source._parse_order_book_diff_message(delta(7, [["bid", "0.08", "20"]]), queue)
        self.assertTrue(queue.empty())
        await self.data_source._parse_order_book_diff_message(dict(delta(8, []), market=""), queue)
        self.assertTrue(queue.empty())

    async def test_sequence_gap_requests_a_fresh_snapshot(self):
        await self.data_source._subscribe_channels(self.ws)
        self.ws.send.reset_mock()
        queue = asyncio.Queue()
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=7), queue)
        self._drain(queue)
        await self.data_source._parse_order_book_diff_message(delta(9, [["bid", "0.08", "20"]]), queue)
        self.assertTrue(queue.empty())
        self.assertEqual([{"method": "BOOK_SNAPSHOT", "params": [f"book:{MARKET}"]}], self._sent())
        self.assertTrue(self._is_logged("INFO", "skipped from seq 7 to 9"))
        await self.data_source._parse_order_book_diff_message(delta(10, [["bid", "0.08", "20"]]), queue)
        self.assertTrue(queue.empty())
        await self.data_source._parse_order_book_snapshot_message(snapshot(seq=10, epoch=EPOCH + 5), queue)
        self.assertEqual(2, len(self._drain(queue)))

    # ----- trades

    async def test_taker_buy_of_yes_is_a_sell_of_no(self):
        queue = asyncio.Queue()
        await self.data_source._parse_trade_message(last_trade("buy", "0.0900", "13"), queue)
        yes, no = self._drain(queue)
        self.assertEqual((YES_PAIR, float(TradeType.BUY.value), 0.09, 13.0),
                         (yes.trading_pair, yes.content["trade_type"], float(yes.content["price"]), float(yes.content["amount"])))
        self.assertEqual((NO_PAIR, float(TradeType.SELL.value), 0.91),
                         (no.trading_pair, no.content["trade_type"], float(no.content["price"])))
        self.assertEqual(yes.trade_id, no.trade_id)
        self.assertEqual(1796290613.0, yes.timestamp)

    async def test_taker_sell_of_yes_is_a_buy_of_no(self):
        queue = asyncio.Queue()
        await self.data_source._parse_trade_message(last_trade("sell", "0.0700", "2"), queue)
        yes, no = self._drain(queue)
        self.assertEqual(float(TradeType.SELL.value), yes.content["trade_type"])
        self.assertEqual(float(TradeType.BUY.value), no.content["trade_type"])
        await self.data_source._parse_trade_message(last_trade("sell", "0.0700", "2"), queue)
        again, _ = self._drain(queue)
        self.assertNotEqual(yes.trade_id, again.trade_id)

    async def test_trades_without_direction_or_price_are_ignored(self):
        queue = asyncio.Queue()
        await self.data_source._parse_trade_message(last_trade(""), queue)
        await self.data_source._parse_trade_message(last_trade("buy", "x"), queue)
        await self.data_source._parse_trade_message(dict(last_trade(), market=""), queue)
        await self.data_source._parse_trade_message(last_trade(market="unknown-market"), queue)
        self.assertTrue(queue.empty())
