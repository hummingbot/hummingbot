import asyncio
import itertools
import time
from typing import Any, Dict, Optional

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.core.api_throttler.async_throttler import AsyncThrottler
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.logger import HummingbotLogger


class PredictasiaxOrderEntry:
    """
    Order entry on the signed-in WebSocket (docs.predictasiax.com/rate-limits#ws-orders):
    PLACE_ORDER and CANCEL_ORDER on a socket of its own, signed in with a token minted with the
    API key. Each request carries a req_id and gets exactly one reply with it. These requests do
    not use the REST orders:create budget; they have per-second limits instead.

    `place` and `cancel` return the reply, or None when the caller should send the request over
    REST instead: order entry is not available for the key, the socket could not be opened, the
    request was refused before it was submitted (RATE_LIMITED, TOO_MANY_IN_FLIGHT), or no answer
    came after WS_ORDER_ATTEMPTS tries. A request that may have reached the platform (the socket
    closed before the reply, or SERVICE_UNAVAILABLE) is sent again with the same client_order_id,
    on the socket and then over REST: the platform never places a second order for it, and
    answers a repeat with the first result or with status DUPLICATE.
    """
    _logger: Optional[HummingbotLogger] = None

    def __init__(self, api_factory: WebAssistantsFactory, throttler: AsyncThrottler,
                 domain: str = CONSTANTS.DEFAULT_DOMAIN):
        self._api_factory = api_factory
        self._throttler = throttler
        self._domain = domain
        self._ws: Optional[WSAssistant] = None
        self._reader: Optional[asyncio.Task] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self._in_flight = asyncio.Semaphore(CONSTANTS.WS_ORDER_IN_FLIGHT)
        self._unavailable_until = 0.0
        self.limits: Dict[str, Any] = {}

    @classmethod
    def logger(cls) -> HummingbotLogger:
        if cls._logger is None:
            cls._logger = HummingbotLogger(__name__)
        return cls._logger

    # ----- public -----

    async def place(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The order_ack for `order` (the body of POST /v1/orders), or None: send it over REST."""
        return await self._call("PLACE_ORDER", {"order": order}, CONSTANTS.WS_PLACE_ORDER_LIMIT_ID)

    async def cancel(self, exchange_order_id: str) -> Optional[Dict[str, Any]]:
        """The cancel_ack for the order, or None: cancel it over REST."""
        return await self._call("CANCEL_ORDER", {"order_id": exchange_order_id}, CONSTANTS.WS_CANCEL_ORDER_LIMIT_ID)

    async def stop(self):
        await self._close()

    # ----- requests -----

    async def _call(self, method: str, params: Dict[str, Any], limit_id: str) -> Optional[Dict[str, Any]]:
        for attempt in range(CONSTANTS.WS_ORDER_ATTEMPTS):
            last = attempt + 1 >= CONSTANTS.WS_ORDER_ATTEMPTS
            ws = await self._socket()
            if ws is None:
                return None
            try:
                async with self._throttler.execute_task(limit_id=limit_id):
                    reply = await self._request(ws, method, params)
            except (ConnectionError, asyncio.TimeoutError) as e:
                self.logger().warning(f"PredictAsiaX order entry: {method} got no reply ({e}); sending it again.")
                # Only the socket this request used: a newer one may already serve other requests.
                await self._close(ws)
                continue
            code = str((reply.get("error") or {}).get("code") or "")
            if code in CONSTANTS.WS_ORDER_ENTRY_OFF_CODES:
                self._unavailable_until = time.time() + CONSTANTS.WS_ORDER_ENTRY_RETRY_AFTER
                self.logger().info(f"PredictAsiaX order entry not available ({code}); using REST.")
                await self._close()
                return None
            if code in CONSTANTS.WS_ORDER_REST_CODES:
                return None
            if code in CONSTANTS.WS_ORDER_SIGN_IN_CODES and not last:
                await self._close()
                continue
            if code == "SERVICE_UNAVAILABLE" and not last:
                await asyncio.sleep(CONSTANTS.WS_ORDER_RETRY_DELAY)
                continue
            if code in CONSTANTS.WS_ORDER_SIGN_IN_CODES or code == "SERVICE_UNAVAILABLE":
                return None
            return reply
        return None

    async def _request(self, ws: WSAssistant, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        async with self._in_flight:
            # The socket may have closed, or been replaced, while the request waited for a slot.
            # It is checked and the request registered with no await in between, so the reply is
            # awaited in the pending map read by this socket's own reader.
            if ws is not self._ws or self._reader is None or self._reader.done():
                raise ConnectionError("order entry socket closed before the request was sent")
            req_id = next(self._ids)
            future = asyncio.get_running_loop().create_future()
            # Each socket has its own pending map: closing one fails only its own requests.
            pending = self._pending
            pending[req_id] = future
            try:
                try:
                    await ws.send(WSJSONRequest(payload={"method": method, "req_id": req_id, **params}))
                except RuntimeError as e:  # WSAssistant raises it when the socket is not connected
                    raise ConnectionError(str(e)) from e
                return await asyncio.wait_for(future, timeout=CONSTANTS.WS_ORDER_REPLY_TIMEOUT)
            finally:
                pending.pop(req_id, None)

    # ----- connection -----

    async def _socket(self) -> Optional[WSAssistant]:
        if time.time() < self._unavailable_until:
            return None
        async with self._lock:
            if self._ws is not None and self._reader is not None and not self._reader.done():
                return self._ws
            await self._close()
            try:
                return await self._connect()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger().warning(f"PredictAsiaX order entry socket unavailable ({e}); using REST.")
                self._unavailable_until = time.time() + CONSTANTS.WS_ORDER_CONNECT_RETRY_AFTER
                await self._close()
                return None

    async def _connect(self) -> Optional[WSAssistant]:
        rest = await self._api_factory.get_rest_assistant()
        response = await rest.execute_request(
            url=web_utils.private_rest_url(CONSTANTS.WS_TOKEN_PATH_URL, domain=self._domain),
            method=RESTMethod.POST,
            data={},
            is_auth_required=True,
            throttler_limit_id=CONSTANTS.WS_TOKEN_PATH_URL,
        )
        token = (web_utils.response_data(response) or {}).get("token")
        if not token:
            raise IOError(f"no WebSocket sign-in token in {response}")
        ws = await self._api_factory.get_ws_assistant()
        self._ws = ws
        await ws.connect(ws_url=web_utils.wss_url(self._domain), ping_timeout=CONSTANTS.WS_PING_INTERVAL)
        await ws.send(WSJSONRequest(payload={"method": "AUTH", "token": token}))
        signed_in = await asyncio.wait_for(self._sign_in(ws), timeout=CONSTANTS.WS_AUTH_TIMEOUT)
        entry = signed_in.get("order_entry") or {}
        if entry.get("available") is not True:
            self._unavailable_until = time.time() + CONSTANTS.WS_ORDER_ENTRY_RETRY_AFTER
            self.logger().info(f"PredictAsiaX order entry not available for this key "
                               f"({entry.get('code')}: {entry.get('message')}); using REST.")
            await self._close()
            return None
        self.limits = entry
        self._apply_limits(entry)
        # Order replies are all this socket needs.
        await ws.send(WSJSONRequest(payload={"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}))
        self._reader = asyncio.get_running_loop().create_task(self._read(ws, self._pending))
        return ws

    def _apply_limits(self, entry: Dict[str, Any]):
        """The account's per-second order and cancel budgets, as reported on sign-in."""
        limits = getattr(self._throttler, "_id_to_limit_map", {})
        pct = getattr(self._throttler, "limits_pct", 1)
        for limit_id, key in ((CONSTANTS.WS_PLACE_ORDER_LIMIT_ID, "orders_per_s"),
                              (CONSTANTS.WS_CANCEL_ORDER_LIMIT_ID, "cancels_per_s")):
            rate_limit = limits.get(limit_id)
            try:
                per_s = float(entry.get(key))
            except (TypeError, ValueError):
                continue
            if rate_limit is not None and per_s >= 1:
                rate_limit.limit = max(1, int(per_s * float(pct)))

    async def _sign_in(self, ws: WSAssistant) -> Dict[str, Any]:
        async for response in ws.iter_messages():
            for message in web_utils.decode_ws_frame(response.data):
                if message.get("type") == "authenticated":
                    return message
                if message.get("type") == "auth_denied":
                    raise ConnectionError(f"sign-in refused: {message}")
        raise ConnectionError("socket closed before sign-in completed")

    async def _read(self, ws: WSAssistant, pending: Dict[int, asyncio.Future]):
        try:
            while True:
                try:
                    await asyncio.wait_for(self._dispatch(ws, pending), timeout=CONSTANTS.WS_PING_INTERVAL)
                    return
                except asyncio.TimeoutError:
                    await ws.send(WSJSONRequest(payload={"type": "ping"}))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().warning(f"PredictAsiaX order entry socket closed ({e}).")
        finally:
            self._fail_pending(pending)

    @staticmethod
    async def _dispatch(ws: WSAssistant, pending: Dict[int, asyncio.Future]):
        async for response in ws.iter_messages():
            for message in web_utils.decode_ws_frame(response.data):
                future = pending.get(message.get("req_id"))
                if future is not None and not future.done():
                    future.set_result(message)

    @staticmethod
    def _fail_pending(pending: Dict[int, asyncio.Future]):
        for future in list(pending.values()):
            if not future.done():
                future.set_exception(ConnectionError("order entry socket closed"))

    async def _close(self, only: Optional[WSAssistant] = None):
        """Closes the socket, or nothing when `only` is given and is no longer the current socket."""
        if only is not None and only is not self._ws:
            return
        reader, self._reader = self._reader, None
        ws, self._ws = self._ws, None
        if reader is not None and not reader.done():
            reader.cancel()
        pending, self._pending = self._pending, {}
        self._fail_pending(pending)
        if ws is not None:
            try:
                await ws.disconnect()
            except Exception:
                pass
