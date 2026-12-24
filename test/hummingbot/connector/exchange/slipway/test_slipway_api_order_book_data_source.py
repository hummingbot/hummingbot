import asyncio
import re
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, patch

from aioresponses import aioresponses
from bidict import bidict

from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS, slipway_web_utils as web_utils
from hummingbot.connector.exchange.slipway.slipway_api_order_book_data_source import (
    SlipwayAPIOrderBookDataSource,
    parse_time,
)
from hummingbot.connector.exchange.slipway.slipway_exchange import SlipwayExchange
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.order_book import OrderBook
from hummingbot.core.data_type.order_book_message import OrderBookMessageType

API = "https://example.test/practice"


class SlipwayAPIOrderBookDataSourceTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.trading_pair = "SLIP-USDC"
        self.connector = SlipwayExchange(slipway_private_key="1f" * 32, slipway_access_code="code",
                                         slipway_api_url=API, trading_pairs=[self.trading_pair],
                                         trading_required=False)
        self.connector._set_trading_pair_symbol_map(bidict({"2": self.trading_pair}))
        self.data_source = SlipwayAPIOrderBookDataSource(trading_pairs=[self.trading_pair], connector=self.connector)
        self.data_source.logger().setLevel(1)
        self.data_source.logger().addHandler(self)

    def handle(self, record):
        self.log_records.append(record)

    @staticmethod
    def url(path):
        return re.compile("^" + re.escape(web_utils.public_rest_url(path, API)) + r"(\?.*)?$")

    @staticmethod
    def book():
        return {"market": 2,
                "bids": [{"price": "1.280620000000000000", "quantity": "434070000", "orders": 3},
                         {"price": "1.2700", "quantity": "1000000", "orders": 1}],
                "asks": [{"price": "1.280630000000000000", "quantity": "980840000", "orders": 9}]}

    @staticmethod
    def trades(*rows):
        return {"market": 2, "trades": [
            {"height": h, "time": "2026-12-16T05:21:48.54490806Z", "market": 2, "price": p, "volume": v}
            for h, p, v in rows]}

    @aioresponses()
    async def test_order_book_snapshot(self, mock_api):
        mock_api.get(self.url(CONSTANTS.BOOK_PATH), payload=self.book())
        msg = await self.data_source._order_book_snapshot(self.trading_pair)
        self.assertEqual(OrderBookMessageType.SNAPSHOT, msg.type)
        self.assertEqual(self.trading_pair, msg.content["trading_pair"])
        self.assertEqual([[1.28062, 434.07], [1.27, 1.0]], msg.content["bids"])
        self.assertEqual([[1.28063, 980.84]], msg.content["asks"])
        request = list(mock_api.requests.values())[0][0]
        self.assertEqual({"market": "2"}, request.kwargs["params"])
        self.assertEqual("Bearer code", request.kwargs["headers"]["Authorization"])

    @aioresponses()
    async def test_get_new_order_book(self, mock_api):
        mock_api.get(self.url(CONSTANTS.BOOK_PATH), payload=self.book())
        ob: OrderBook = await self.data_source.get_new_order_book(self.trading_pair)
        bids = list(ob.bid_entries())
        asks = list(ob.ask_entries())
        self.assertEqual(2, len(bids))
        self.assertEqual(1.28062, bids[0].price)
        self.assertEqual(1.28063, asks[0].price)

    @aioresponses()
    async def test_new_trades_skip_history_then_tick_rule(self, mock_api):
        mock_api.get(self.url(CONSTANTS.TRADES_PATH),
                     payload=self.trades((100, "1.25", "1000000"), (101, "1.26", "2000000")))
        self.assertEqual([], await self.data_source._new_trades(self.trading_pair))
        mock_api.get(self.url(CONSTANTS.TRADES_PATH),
                     payload=self.trades((103, "1.24", "4000000"), (102, "1.27", "3000000"), (101, "1.26", "2000000")))
        msgs = await self.data_source._new_trades(self.trading_pair)
        self.assertEqual(["102", "103"], [m.content["trade_id"] for m in msgs])
        self.assertEqual(float(TradeType.BUY.value), msgs[0].content["trade_type"])   # 1.26 -> 1.27 uptick
        self.assertEqual(float(TradeType.SELL.value), msgs[1].content["trade_type"])  # 1.27 -> 1.24 downtick
        self.assertEqual(4.0, msgs[1].content["amount"])
        self.assertEqual(OrderBookMessageType.TRADE, msgs[0].type)

    @aioresponses()
    async def test_poll_once_queues_snapshot_and_trades(self, mock_api):
        mock_api.get(self.url(CONSTANTS.BOOK_PATH), payload=self.book(), repeat=True)
        mock_api.get(self.url(CONSTANTS.TRADES_PATH), payload=self.trades((100, "1.25", "1000000")))
        mock_api.get(self.url(CONSTANTS.TRADES_PATH), payload=self.trades((101, "1.3", "1000000")))
        await self.data_source._poll_once()
        await self.data_source._poll_once()
        snapshots = self.data_source._message_queue[self.data_source._snapshot_messages_queue_key]
        trades = self.data_source._message_queue[self.data_source._trade_messages_queue_key]
        self.assertEqual(2, snapshots.qsize())
        self.assertEqual(1, trades.qsize())

        out = asyncio.Queue()
        await self.data_source._parse_trade_message(trades.get_nowait(), out)
        await self.data_source._parse_order_book_snapshot_message(snapshots.get_nowait(), out)
        await self.data_source._parse_order_book_diff_message({}, out)
        self.assertEqual(2, out.qsize())

    async def test_listen_for_subscriptions_logs_and_retries(self):
        self.data_source._poll_once = AsyncMock(side_effect=[Exception("boom"), asyncio.CancelledError()])
        self.data_source._sleep = AsyncMock()
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.listen_for_subscriptions()
        self.assertTrue(any(r.levelname == "WARNING" and "poll failed" in r.getMessage() for r in self.log_records))

    async def test_subscribe_and_unsubscribe(self):
        self.assertTrue(await self.data_source.subscribe_to_trading_pair("ATOM-USDC"))
        self.assertIn("ATOM-USDC", self.data_source._trading_pairs)
        self.assertTrue(await self.data_source.unsubscribe_from_trading_pair("ATOM-USDC"))
        self.assertNotIn("ATOM-USDC", self.data_source._trading_pairs)

    async def test_get_last_traded_prices_delegates(self):
        with patch.object(self.connector, "get_last_traded_prices", AsyncMock(return_value={"SLIP-USDC": 1.2})):
            self.assertEqual({"SLIP-USDC": 1.2}, await self.data_source.get_last_traded_prices(["SLIP-USDC"]))

    def test_parse_time(self):
        self.assertAlmostEqual(1797398508.544908, parse_time("2026-12-16T05:21:48.54490806Z"), places=5)
        self.assertAlmostEqual(1797398508.0, parse_time("2026-12-16T05:21:48Z"), places=5)
        self.assertGreater(parse_time(None), 0)
        self.assertGreater(parse_time("not a time"), 0)
