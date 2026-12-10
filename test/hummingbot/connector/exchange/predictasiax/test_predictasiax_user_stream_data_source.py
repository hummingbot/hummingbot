import asyncio
import gzip
import json
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, patch

import aiohttp
from aioresponses import aioresponses

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_api_user_stream_data_source import (
    PredictasiaxAPIUserStreamDataSource,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_auth import PredictasiaxAuth
from hummingbot.connector.exchange.predictasiax.predictasiax_exchange import PredictasiaxExchange
from hummingbot.connector.test_support.network_mocking_assistant import NetworkMockingAssistant


class PredictasiaxUserStreamDataSourceTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.mocking_assistant = NetworkMockingAssistant()
        await self.mocking_assistant.async_init()
        self.auth = PredictasiaxAuth(api_key="sk_live_test")  # noqa: mock
        self.connector = PredictasiaxExchange(predictasiax_api_key="sk_live_test",  # noqa: mock
                                              trading_pairs=[], trading_required=False)
        self.connector._web_assistants_factory._auth = self.auth
        self.data_source = PredictasiaxAPIUserStreamDataSource(
            auth=self.auth, connector=self.connector, api_factory=self.connector._web_assistants_factory)
        self.data_source.logger().setLevel(1)
        self.data_source.logger().addHandler(self)
        self.listening_task = None
        self.token_url = web_utils.private_rest_url(CONSTANTS.WS_TOKEN_PATH_URL)

    def tearDown(self) -> None:
        self.listening_task and self.listening_task.cancel()
        super().tearDown()

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, level: str, message: str) -> bool:
        return any(r.levelname == level and message in r.getMessage() for r in self.log_records)

    def _token_response(self, token="wst_abc"):
        return json.dumps({"ok": True, "data": {"token": token, "expires_in": 900, "expires_at_ms": 1}})

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_signs_in_and_forwards_account_events(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token_response())
        ws = self.mocking_assistant.create_websocket_mock()
        ws_connect_mock.return_value = ws
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps({"type": "welcome"}))
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps({"type": "authenticated"}))
        self.mocking_assistant.add_websocket_aiohttp_message(
            ws, json.dumps({"type": "user_orders_update", "event": "filled"}))
        self.mocking_assistant.add_websocket_aiohttp_message(
            ws, gzip.compress(json.dumps([{"type": "fast_tick"}, {"type": "balance_updated"}]).encode()),
            message_type=aiohttp.WSMsgType.BINARY)
        queue = asyncio.Queue()
        self.listening_task = self.local_event_loop.create_task(self.data_source.listen_for_user_stream(queue))
        first = await asyncio.wait_for(queue.get(), timeout=2)
        second = await asyncio.wait_for(queue.get(), timeout=2)
        self.assertEqual("user_orders_update", first["type"])
        self.assertEqual("balance_updated", second["type"])
        sent = self.mocking_assistant.json_messages_sent_through_websocket(ws)
        self.assertEqual({"method": "AUTH", "token": "wst_abc"}, sent[0])
        self.assertEqual({"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}, sent[1])
        self.assertTrue(self._is_logged("INFO", "private WebSocket connection authenticated"))
        self.assertEqual("Bearer sk_live_test",
                         list(mock_api.requests.values())[0][0].kwargs["headers"]["Authorization"])

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_sign_in_refused(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token_response())
        ws = self.mocking_assistant.create_websocket_mock()
        ws_connect_mock.return_value = ws
        self.mocking_assistant.add_websocket_aiohttp_message(
            ws, json.dumps({"type": "auth_denied", "code": "invalid_token"}))
        with patch("hummingbot.core.web_assistant.ws_assistant.WSAssistant.disconnect",
                   new_callable=AsyncMock) as disconnect:
            with self.assertRaises(ConnectionError):
                await self.data_source._connected_websocket_assistant()
        # The socket is closed here: the base class never got it.
        disconnect.assert_awaited_once()

    @aioresponses()
    async def test_missing_token_raises(self, mock_api):
        mock_api.post(self.token_url, body=json.dumps({"ok": True, "data": {}}))
        with self.assertRaises(IOError):
            await self.data_source._sign_in_token()

    async def test_wait_for_sign_in_when_socket_closes(self):
        ws = AsyncMock()

        async def frames():
            yield type("R", (), {"data": "not json"})()

        ws.iter_messages = frames
        with self.assertRaises(ConnectionError):
            await self.data_source._wait_for_sign_in(ws)

    @patch.object(CONSTANTS, "WS_PING_INTERVAL", 0.05)
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_quiet_stream_sends_application_ping(self, ws_connect_mock):
        ws = self.mocking_assistant.create_websocket_mock()
        ws_connect_mock.return_value = ws
        await ws_connect_mock.return_value.__aenter__()
        assistant = await self.connector._web_assistants_factory.get_ws_assistant()
        await assistant.connect(ws_url="wss://predictasiax.com/ws")
        task = self.local_event_loop.create_task(
            self.data_source._process_websocket_messages(assistant, asyncio.Queue()))
        sent = []
        for _ in range(40):
            await asyncio.sleep(0.02)
            sent = self.mocking_assistant.json_messages_sent_through_websocket(ws)
            if {"type": "ping"} in sent:
                break
        task.cancel()
        self.assertIn({"type": "ping"}, sent)

    async def test_process_websocket_messages_returns_when_stream_ends(self):
        ws = AsyncMock()

        async def no_messages():
            return
            yield  # pragma: no cover

        ws.iter_messages = no_messages
        await self.data_source._process_websocket_messages(ws, asyncio.Queue())
