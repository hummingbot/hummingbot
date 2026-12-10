import asyncio
import json
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, patch

import aiohttp
from aioresponses import aioresponses

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_order_entry import PredictasiaxOrderEntry
from hummingbot.connector.test_support.network_mocking_assistant import NetworkMockingAssistant
from hummingbot.core.api_throttler.async_throttler import AsyncThrottler

ORDER = {"market_id": "btc-200k-2026", "side": "yes", "action": "buy", "size": "10",
         "client_order_id": "PAXB1", "order_type": "limit", "price": "0.42"}
AVAILABLE = {"available": True, "rate_tier": "t1", "orders_per_s": 25, "orders_burst": 50,
             "cancels_per_s": 50, "cancels_burst": 100, "open_orders": 500, "batch_max": 20, "in_flight": 64}


class PredictasiaxOrderEntryTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.mocking_assistant = NetworkMockingAssistant()
        await self.mocking_assistant.async_init()
        self.throttler = AsyncThrottler(CONSTANTS.RATE_LIMITS)
        self.factory = web_utils.build_api_factory(throttler=self.throttler)
        self.entry = PredictasiaxOrderEntry(self.factory, self.throttler)
        self.entry.logger().setLevel(1)
        self.entry.logger().addHandler(self)
        self.token_url = web_utils.private_rest_url(CONSTANTS.WS_TOKEN_PATH_URL)

    async def asyncTearDown(self) -> None:
        await self.entry.stop()
        await super().asyncTearDown()

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, level: str, message: str) -> bool:
        return any(r.levelname == level and message in r.getMessage() for r in self.log_records)

    @staticmethod
    def _token(token="wst_abc"):
        return json.dumps({"ok": True, "data": {"token": token, "expires_in": 900}})

    def _socket(self, order_entry=None):
        ws = self.mocking_assistant.create_websocket_mock()
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps({"type": "welcome"}))
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps(
            {"type": "authenticated", "order_entry": AVAILABLE if order_entry is None else order_entry}))
        return ws

    def _requests(self, ws, method):
        return [m for m in self.mocking_assistant.json_messages_sent_through_websocket(ws) if m.get("method") == method]

    async def _reply(self, ws, method, count, reply):
        """Once the count-th `method` request is sent, answer it with `reply` and its req_id."""
        for _ in range(200):
            sent = self._requests(ws, method)
            if len(sent) >= count:
                self.mocking_assistant.add_websocket_aiohttp_message(
                    ws, json.dumps({**reply, "req_id": sent[count - 1]["req_id"]}))
                return sent[count - 1]
            await asyncio.sleep(0.005)
        raise AssertionError(f"{method} #{count} not sent")

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_place_and_cancel_on_one_socket(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token())
        ws = self._socket()
        ws_connect_mock.return_value = ws
        ack = {"type": "order_ack", "ok": True, "data": {"order_id": "o1", "status": "OPEN"}}
        task = asyncio.ensure_future(self.entry.place(ORDER))
        sent = await self._reply(ws, "PLACE_ORDER", 1, ack)
        self.assertEqual("o1", (await task)["data"]["order_id"])
        self.assertEqual(ORDER, sent["order"])
        messages = self.mocking_assistant.json_messages_sent_through_websocket(ws)
        self.assertEqual({"method": "AUTH", "token": "wst_abc"}, messages[0])
        self.assertEqual({"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}, messages[1])
        self.assertEqual(AVAILABLE, self.entry.limits)
        self.assertEqual(25, self.throttler._id_to_limit_map[CONSTANTS.WS_PLACE_ORDER_LIMIT_ID].limit)
        self.assertEqual(50, self.throttler._id_to_limit_map[CONSTANTS.WS_CANCEL_ORDER_LIMIT_ID].limit)

        task = asyncio.ensure_future(self.entry.cancel("o1"))
        sent = await self._reply(ws, "CANCEL_ORDER", 1, {"type": "cancel_ack", "ok": True,
                                                         "data": {"order_id": "o1", "cancelled": True}})
        self.assertTrue((await task)["data"]["cancelled"])
        self.assertEqual("o1", sent["order_id"])
        self.assertNotEqual(self._requests(ws, "PLACE_ORDER")[0]["req_id"], sent["req_id"])
        self.assertEqual(1, ws_connect_mock.call_count)
        # Frames without a pending req_id are ignored.
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps({"type": "pong", "req_id": 99}))
        await asyncio.sleep(0.01)

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_key_without_order_entry_uses_rest(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token())
        ws_connect_mock.return_value = self._socket(
            {"available": False, "code": "ORDER_ENTRY_NOT_AVAILABLE", "message": "builder accounts only"})
        self.assertIsNone(await self.entry.place(ORDER))
        self.assertTrue(self._is_logged("INFO", "order entry not available for this key (ORDER_ENTRY_NOT_AVAILABLE"))
        self.assertIsNone(await self.entry.cancel("o1"))
        self.assertEqual(1, ws_connect_mock.call_count)

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_refusals_before_submission(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token())
        ws = self._socket({"available": True, "orders_per_s": "x"})
        ws_connect_mock.return_value = ws
        refused = {"type": "order_ack", "ok": False, "error": {"code": "RATE_LIMITED", "retry_after_ms": 50}}
        task = asyncio.ensure_future(self.entry.place(ORDER))
        await self._reply(ws, "PLACE_ORDER", 1, refused)
        self.assertIsNone(await task)
        self.assertEqual(CONSTANTS.WS_ORDERS_PER_S,
                         self.throttler._id_to_limit_map[CONSTANTS.WS_PLACE_ORDER_LIMIT_ID].limit)
        # The socket stays in use; a key-level refusal turns it off.
        task = asyncio.ensure_future(self.entry.place(ORDER))
        await self._reply(ws, "PLACE_ORDER", 2, {"type": "order_ack", "ok": False,
                                                 "error": {"code": "TIER_NOT_ELIGIBLE", "message": "sandbox"}})
        self.assertIsNone(await task)
        self.assertTrue(self._is_logged("INFO", "order entry not available (TIER_NOT_ELIGIBLE)"))
        self.assertIsNone(await self.entry.place(ORDER))
        self.assertEqual(2, len(self._requests(ws, "PLACE_ORDER")))

    @patch.object(CONSTANTS, "WS_ORDER_RETRY_DELAY", 0)
    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_unknown_outcome_is_resent_with_the_same_order(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        ws1, ws2 = self._socket(), self._socket()
        ws_connect_mock.side_effect = [ws1, ws2]
        task = asyncio.ensure_future(self.entry.place(ORDER))
        await self._reply(ws1, "PLACE_ORDER", 1, {"ok": False, "error": {"code": "SERVICE_UNAVAILABLE"}})
        await self._reply(ws1, "PLACE_ORDER", 2, {"ok": False, "error": {"code": "SESSION_EXPIRED"}})
        await self._reply(ws2, "PLACE_ORDER", 1, {"ok": True, "data": {"order_id": "o1", "replay": True}})
        self.assertTrue((await task)["data"]["replay"])
        self.assertEqual([ORDER, ORDER], [m["order"] for m in self._requests(ws1, "PLACE_ORDER")])
        self.assertEqual(2, ws_connect_mock.call_count)

    @patch.object(CONSTANTS, "WS_ORDER_RETRY_DELAY", 0)
    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_no_answer_after_every_attempt_uses_rest(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token())
        ws = self._socket()
        ws_connect_mock.return_value = ws
        task = asyncio.ensure_future(self.entry.place(ORDER))
        for n in range(1, CONSTANTS.WS_ORDER_ATTEMPTS + 1):
            await self._reply(ws, "PLACE_ORDER", n, {"ok": False, "error": {"code": "SERVICE_UNAVAILABLE"}})
        self.assertIsNone(await task)

    @patch.object(CONSTANTS, "WS_ORDER_RETRY_DELAY", 0)
    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_expired_sign_in_on_the_last_attempt_uses_rest(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        sockets = [self._socket() for _ in range(CONSTANTS.WS_ORDER_ATTEMPTS)]
        ws_connect_mock.side_effect = sockets
        task = asyncio.ensure_future(self.entry.place(ORDER))
        for ws in sockets:
            await self._reply(ws, "PLACE_ORDER", 1, {"ok": False, "error": {"code": "AUTH_REQUIRED"}})
        self.assertIsNone(await task)

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_socket_closed_before_the_reply(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        ws1, ws2 = self._socket(), self._socket()
        ws_connect_mock.side_effect = [ws1, ws2]
        task = asyncio.ensure_future(self.entry.place(ORDER))
        for _ in range(200):
            if self._requests(ws1, "PLACE_ORDER"):
                break
            await asyncio.sleep(0.005)
        self.mocking_assistant.add_websocket_aiohttp_message(ws1, "", message_type=aiohttp.WSMsgType.CLOSE)
        await self._reply(ws2, "PLACE_ORDER", 1, {"ok": True, "data": {"order_id": "o1"}})
        self.assertEqual("o1", (await task)["data"]["order_id"])
        self.assertTrue(self._is_logged("WARNING", "PLACE_ORDER got no reply"))

    @patch.object(CONSTANTS, "WS_ORDER_REPLY_TIMEOUT", 0.05)
    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_reply_timeout_is_resent(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        ws1, ws2 = self._socket(), self._socket()
        ws_connect_mock.side_effect = [ws1, ws2]
        task = asyncio.ensure_future(self.entry.place(ORDER))
        await self._reply(ws2, "PLACE_ORDER", 1, {"ok": True, "data": {"order_id": "o1"}})
        self.assertEqual("o1", (await task)["data"]["order_id"])
        self.assertEqual(1, len(self._requests(ws1, "PLACE_ORDER")))

    @aioresponses()
    async def test_socket_that_cannot_open_uses_rest(self, mock_api):
        mock_api.post(self.token_url, body=json.dumps({"ok": True, "data": {}}))
        self.assertIsNone(await self.entry.place(ORDER))
        self.assertTrue(self._is_logged("WARNING", "order entry socket unavailable"))
        self.assertIsNone(await self.entry.cancel("o1"))
        self.assertEqual(1, len(mock_api.requests))

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_sign_in_refused_or_cut_off(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        ws = self.mocking_assistant.create_websocket_mock()
        self.mocking_assistant.add_websocket_aiohttp_message(ws, json.dumps({"type": "auth_denied", "code": "x"}))
        ws_connect_mock.return_value = ws
        self.assertIsNone(await self.entry.place(ORDER))
        self.assertTrue(self._is_logged("WARNING", "sign-in refused"))

        closed = AsyncMock()

        async def frames():
            yield type("R", (), {"data": "not json"})()

        closed.iter_messages = frames
        with self.assertRaises(ConnectionError):
            await self.entry._sign_in(closed)

    @patch.object(CONSTANTS, "WS_PING_INTERVAL", 0.05)
    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_quiet_socket_is_pinged_and_errors_close_it(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token())
        ws = self._socket()
        ws_connect_mock.return_value = ws
        self.assertIsNotNone(await self.entry._socket())
        for _ in range(100):
            if {"type": "ping"} in self.mocking_assistant.json_messages_sent_through_websocket(ws):
                break
            await asyncio.sleep(0.01)
        self.assertIn({"type": "ping"}, self.mocking_assistant.json_messages_sent_through_websocket(ws))
        self.mocking_assistant.add_websocket_aiohttp_exception(ws, RuntimeError("boom"))
        reader = self.entry._reader
        await asyncio.wait_for(asyncio.shield(reader), timeout=1)
        self.assertTrue(self._is_logged("WARNING", "order entry socket closed (boom)"))

    async def test_request_after_the_socket_was_replaced_is_not_sent(self):
        old, new = AsyncMock(), AsyncMock()
        self.entry._ws = new
        self.entry._reader = asyncio.ensure_future(asyncio.sleep(10))
        try:
            with self.assertRaisesRegex(ConnectionError, "closed before the request was sent"):
                await self.entry._request(old, "PLACE_ORDER", {"order": ORDER})
            old.send.assert_not_awaited()
            # Closing on behalf of the old socket leaves the new one open.
            await self.entry._close(old)
            self.assertIs(new, self.entry._ws)
            new.disconnect.assert_not_awaited()
        finally:
            self.entry._reader.cancel()

    async def test_send_on_a_disconnected_socket_is_a_connection_error(self):
        ws = AsyncMock()
        ws.send.side_effect = RuntimeError("WS is not connected.")
        self.entry._ws = ws
        reader = asyncio.ensure_future(asyncio.sleep(10))
        self.entry._reader = reader
        try:
            with self.assertRaisesRegex(ConnectionError, "WS is not connected"):
                await self.entry._request(ws, "PLACE_ORDER", {"order": ORDER})
            self.assertEqual({}, self.entry._pending)
        finally:
            reader.cancel()

    @aioresponses()
    @patch("aiohttp.ClientSession.ws_connect", new_callable=AsyncMock)
    async def test_request_queued_behind_a_closed_socket_goes_on_the_next(self, mock_api, ws_connect_mock):
        mock_api.post(self.token_url, body=self._token(), repeat=True)
        ws1, ws2 = self._socket(), self._socket()
        ws_connect_mock.side_effect = [ws1, ws2]
        socket1 = await self.entry._socket()
        # The socket closes while the request waits for an in-flight slot.
        await self.entry._close()
        task = asyncio.ensure_future(self.entry._request(socket1, "PLACE_ORDER", {"order": ORDER}))
        with self.assertRaises(ConnectionError):
            await task
        self.assertEqual([], self._requests(ws1, "PLACE_ORDER"))
        reply = asyncio.ensure_future(self.entry.place(ORDER))
        await self._reply(ws2, "PLACE_ORDER", 1, {"ok": True, "data": {"order_id": "o1"}})
        self.assertEqual("o1", (await reply)["data"]["order_id"])

    async def test_stop_tolerates_a_failing_disconnect(self):
        ws = AsyncMock()
        ws.disconnect.side_effect = RuntimeError("gone")
        self.entry._ws = ws
        await self.entry.stop()
        self.assertIsNone(self.entry._ws)

    def test_logger(self):
        PredictasiaxOrderEntry._logger = None
        self.assertIs(PredictasiaxOrderEntry.logger(), PredictasiaxOrderEntry.logger())
