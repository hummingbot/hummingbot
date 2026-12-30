from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from hummingbot.connector.derivative.parcl_v4_perpetual import (
    parcl_v4_perpetual_constants as CONSTANTS,
    parcl_v4_perpetual_web_utils as web_utils,
)
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.logger import HummingbotLogger


class ParclV4PerpetualAPIUserStreamDataSource(UserStreamTrackerDataSource):
    """
    Account-scoped WebSocket user stream for Parcl V4.

    Subscribes to `orders`, `fills`, and `liquidations` channels for the
    configured numeric `account_id`.
    """

    _logger: Optional[HummingbotLogger] = None

    def __init__(
        self,
        auth: AuthBase,
        account_id: int,
        api_factory: WebAssistantsFactory,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ) -> None:
        super().__init__()
        self._auth = auth
        self._account_id = int(account_id)
        self._api_factory = api_factory
        self._domain = domain

    @property
    def account_id(self) -> int:
        return self._account_id

    def build_subscribe_payload(self) -> Dict[str, Any]:
        """Construct the Parcl V4 WS subscribe payload for account user streams."""
        channels: List[Dict[str, Any]] = [
            {"channel": CONSTANTS.WS_CHANNEL_ORDERS, "account_id": self._account_id},
            {"channel": CONSTANTS.WS_CHANNEL_FILLS, "account_id": self._account_id},
            {"channel": CONSTANTS.WS_CHANNEL_LIQUIDATIONS, "account_id": self._account_id},
        ]
        return {
            "type": "subscribe",
            "channels": channels,
        }

    async def _connected_websocket_assistant(self) -> WSAssistant:
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(
            ws_url=web_utils.wss_url(self._domain),
            ping_timeout=CONSTANTS.PING_TIMEOUT,
            message_timeout=CONSTANTS.WS_HEARTBEAT_TIME_INTERVAL,
        )
        return ws

    async def _send_ping(self, websocket_assistant: WSAssistant) -> None:
        ping_request = WSJSONRequest(payload={"type": "ping"})
        await websocket_assistant.send(ping_request)

    async def _subscribe_channels(self, websocket_assistant: WSAssistant) -> None:
        try:
            subscribe_request = WSJSONRequest(payload=self.build_subscribe_payload())
            await websocket_assistant.send(subscribe_request)
            self.logger().info(
                f"Subscribed to Parcl V4 user stream channels (orders, fills, liquidations) "
                f"for account_id={self._account_id}."
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().error(
                "Unexpected error occurred subscribing to Parcl V4 user stream channels.",
                exc_info=True,
            )
            raise

    async def _process_event_message(
        self,
        event_message: Dict[str, Any],
        queue: asyncio.Queue,
    ) -> None:
        if not isinstance(event_message, dict):
            return
        msg_type = event_message.get("type")
        if msg_type == CONSTANTS.WS_MSG_PONG:
            return
        if msg_type in (
            CONSTANTS.WS_MSG_ORDER_PLACED,
            CONSTANTS.WS_MSG_ORDER_CANCELED,
            CONSTANTS.WS_MSG_FILL,
            CONSTANTS.WS_MSG_LIQUIDATION,
        ):
            queue.put_nowait(event_message)

    async def _process_websocket_messages(
        self,
        websocket_assistant: WSAssistant,
        queue: asyncio.Queue,
    ) -> None:
        while True:
            try:
                await super()._process_websocket_messages(
                    websocket_assistant=websocket_assistant,
                    queue=queue,
                )
                break
            except asyncio.TimeoutError:
                await self._send_ping(websocket_assistant=websocket_assistant)
