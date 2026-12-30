import asyncio
import json
import re
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock

from aioresponses import aioresponses

from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS, slipway_web_utils as web_utils
from hummingbot.connector.exchange.slipway.slipway_api_user_stream_data_source import SlipwayAPIUserStreamDataSource
from hummingbot.connector.exchange.slipway.slipway_exchange import SlipwayExchange

API = "https://example.test/practice"


class SlipwayAPIUserStreamDataSourceTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.connector = SlipwayExchange(slipway_private_key="1f" * 32, slipway_access_code="code",
                                         slipway_api_url=API, trading_pairs=["SLIP-USDC"])
        self.data_source = SlipwayAPIUserStreamDataSource(connector=self.connector)
        self.data_source.logger().setLevel(1)
        self.data_source.logger().addHandler(self)
        self.stream_url = re.compile("^" + re.escape(web_utils.public_rest_url(CONSTANTS.STREAM_PATH, API)) + r"(\?.*)?$")

    def handle(self, record):
        self.log_records.append(record)

    @aioresponses()
    async def test_follow_parses_server_sent_events(self, mock_api):
        block1 = {"height": 10, "time": "2026-12-16T05:21:48Z", "trades": [], "fills": []}
        block2 = {"height": 11, "fills": [{"order": "7", "side": "buy", "quantity": "1000000", "price": "1.2"}]}
        body = ": keep-alive\n\n" + "data: " + json.dumps(block1) + "\n\n" + "data:" + json.dumps(block2) + "\n\n"
        mock_api.get(self.stream_url, body=body, status=200)
        queue = asyncio.Queue()
        with self.assertRaises(ConnectionError):
            await self.data_source._follow(queue)
        self.assertEqual(2, queue.qsize())
        self.assertEqual(block1, queue.get_nowait())
        self.assertEqual(block2, queue.get_nowait())
        self.assertGreater(self.data_source.last_recv_time, 0)
        request = list(mock_api.requests.values())[0][0]
        self.assertEqual({"owner": self.connector.address}, request.kwargs["params"])
        self.assertEqual("Bearer code", request.kwargs["headers"]["Authorization"])
        self.assertEqual("text/event-stream", request.kwargs["headers"]["Accept"])

    @aioresponses()
    async def test_follow_raises_on_http_error(self, mock_api):
        mock_api.get(self.stream_url, body="send your access code", status=401)
        with self.assertRaises(IOError) as e:
            await self.data_source._follow(asyncio.Queue())
        self.assertIn("401", str(e.exception))

    async def test_listen_reconnects_and_flags_gap(self):
        self.data_source._follow = AsyncMock(side_effect=[ConnectionError("stream closed"), asyncio.CancelledError()])
        self.data_source._sleep = AsyncMock()
        self.connector._stream_gap = MagicMock()
        with self.assertRaises(asyncio.CancelledError):
            await self.data_source.listen_for_user_stream(asyncio.Queue())
        self.connector._stream_gap.assert_called_once()
        self.assertTrue(any("block stream dropped" in r.getMessage() for r in self.log_records))

    async def test_unused_websocket_hooks(self):
        with self.assertRaises(NotImplementedError):
            await self.data_source._connected_websocket_assistant()
        with self.assertRaises(NotImplementedError):
            await self.data_source._subscribe_channels(None)
        await self.data_source.stop()
        await self.data_source._on_user_stream_interruption(None)
